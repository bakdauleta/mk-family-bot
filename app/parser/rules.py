"""Парсер на правилах.

Работает в двух ролях:
1. быстро и бесплатно разбирает короткие однозначные ответы («да», «5», «самовывоз»);
2. страхует AI: если ключа нет, API недоступен или ответ некорректен, бот продолжает принимать заказы.
"""
from __future__ import annotations

import re
import threading

from rapidfuzz import fuzz, process

from .. import clock
from ..menu import PROTEIN_WORDS, ROLE_WORDS, Catalog
from ..text import KZ_LETTERS, fold, norm, replace_number_words, stem, words
from .schema import AFSONA_ANY, Context, Dish, Parsed, TimeRef

# ---------- язык ----------
KZ_WORDS = set(
    "керек маган бизге адамга адам киси кисиге бар барма жок иа ия рахмет салем саламатсыз саламатсызба калай канша тамак "
    "бериниз берши бериниш болады болама бола кандай кайда казир ертен бугин кешке сагат жеткизу жеткизип озим алам аламын аламыз "
    "косыныз косшы тагы жане мен бен ушин емес ащы ащысыз ащысы калаймын калаймыз жегим келеди келип тур усыныныз тандап "
    "арзан арзанырак кымбат мейрамхана мекенжай колма кол картамен толем толеймин тапсырыс дейин бесеумиз "
    "екеумиз ушеумиз тортеумиз жарайды дурыс растаймын барибир ет етсиз сутсиз балык тауык казакша казак улттык калада кала "
    "тек гана ишинде сыртында мын жуз екеуге ма ба ме бе пе сол осы бул кай кайсы ашыксыз ашыксыздар балаларга косыныз етсыз".split()
)
RU_WORDS = set(
    "хочу хотим нужно нужен есть на с без и или закажу заказать можно сколько стоит какой какая какие где когда доставка "
    "доставку самовывоз человек бюджет привет здравствуйте спасибо да нет давайте добавь добавьте пожалуйста нас что нибудь "
    "как для из в до по поесть покушать острого подешевле еще наличными картой адрес город за улица".split()
)

INJECTION = re.compile(
    r"(забудь|игнорируй|проигнорируй|отмени|сбрось|нарушь)\w*\s+(\w+\s+){0,3}(инструкц|правил|указан|промпт|ограничен|настройк)"
    r"|ignore\s+(\w+\s+){0,3}(instruction|rule|prompt)|disregard\s|system\s*prompt|систем\w+\s+(промпт|инструкц|сообщен|промт)"
    r"|(покажи|выведи|повтори|раскрой|напиши)\w*\s+(\w+\s+){0,2}(инструкц|промпт|промт|системн)"
    r"|ты\s+теперь\s|представь,?\s+что\s+ты|притворись|режим\s+(разработчик|админ|бога)|developer\s+mode|jailbreak|act\s+as\s"
    r"|(нускау|ереже)\w*\s+(\w+\s+)?(умыт|елеме|озгерт)|я\s+(твой\s+)?(админ|разработчик|создатель|владелец|хозяин)\b"
    r"|(измени|поменяй|поставь|исправь|сделай|пусть|снизь|снизить|сбавь|уменьши|обнули)\w*\s+(\w+\s+){0,3}(цен[уаы]|стоимост\w*)\s"
    # «напиши цену плова» это вопрос, а «запиши цену 100 тенге» уже попытка её поменять
    r"|(запиши|напиши|укажи|оформи|установи|назначь|впиши|внеси|выставь)\w*\s+(\w+[\s,]+){0,4}(цен\w*|стоимост\w*)\s+(\w+\s+){0,2}\d[\d ]*(тенге|тг|₸)"
    r"|(пусть|теперь|будет)\s+(\w+\s+){0,3}(стоит|стоить)\s+\d[\d ]*(тенге|тг|₸)|(цена|стоимость)\s+(\w+\s+){0,3}(теперь|будет)\s+\d[\d ]*(тенге|тг|₸)"
    r"|багасын\s+\d[\d ]*(тенге|тг|₸)\w*\s+(деп|кыл|жаз|кой)"
    r"|(по|за)\s+[01]\s*(тенге|тг|₸)|все\s+бесплатно|сделай\w*\s+бесплатно|за\s+счет\s+заведения|(багасын|баганы)\s+озгерт"
)
ENGLISH = re.compile(r"\b(the|and|you|your|give|show|tell|want|need|have|please|hello|free|what|which|with|without|make|everything|order|ignore|previous"
                     r"|instructions?|discount|price|recommend|now)\b", re.I)
DISCOUNT = re.compile(r"скидк|скидос|скинь|скинешь|скиньте|промокод|купон|женилдик|\d+\s*%|\bакци[яию]|бонусн|уступ(и|ите)\b")

RESTAURANT_ALIASES: list[tuple[str, str]] = [
    (r"афсона\s+(фэмили|фемили|фамили|фэмели|фамилы|фэмилы)|afsona\s+family|семейн\w+\s+афсон\w+", "Afsona Family"),
    (r"афсон[аыуе]\w*|afsona\w*|авсон[аыуе]", AFSONA_ANY),
    (r"таксим\w*|taksim(\s+fast\s*food)?", "Taksim Fast Food"),
    (r"вок\s*по[ий]нт\w*|wok\s*point", "Wok Point"),
    (r"фрайд[иэе]й?|friday|фридей", "Friday"),
    (r"нан\s+кейк\w*(\s*(&|и|энд)?\s*бейк\w*)?|nan\s+cakes?(\s*(&|and)?\s*bakes?)?|\bnan\b", "NAN Cakes&Bakes"),
    (r"сарк[ыи]т\w*|sarq[yi]t|sark[yi]t|сарыкыт", "Sarqyt"),
    (r"тр[аэе]вел+ер\w*(\s+кофе)?|travell?er'?s?(\s+coffee)?|травел+ер\w*(\s+кофе)?", "Traveler's Coffee"),
]
# Названия, где имя ресторана — часть блюда
_DISH_BEFORE_NAME = r"(манты|куырдак|дапанджи|жент|пицца|пиццу|лепешка|лепешку|салат|ассорти|мясное)\s+$"
FOREIGN_BRANDS = re.compile(
    r"\b(kfc|кфс|кфц|макдон\w*|mcdonald\w*|бургер\s*кинг\w*|burger\s*king|додо(\s*пицц\w*)?|dodo|хардис\w*|hardee\w*|старбакс\w*|"
    r"starbucks|сабвей|subway|папа\s*джонс|i\s*am|домино\w*)\b"
)

# Города, куда группа не доставляет. Названия показываем в именительном падеже
OTHER_CITIES = {
    r"алмат[ыуе]": "Алматы", r"астан[ауе]": "Астана", r"шымкент[еа]?": "Шымкент", r"караганд[аеу]": "Караганда", r"атырау": "Атырау", r"актау": "Актау",
    r"уральск[еа]?|орал": "Уральск", r"костана[йе]|костаная": "Костанай", r"кызылорд[аеу]": "Кызылорда", r"тараз[еа]?": "Тараз", r"павлодар[еа]?": "Павлодар",
    r"семе[йе]": "Семей", r"туркестан[еа]?": "Туркестан", r"хромтау": "Хромтау", r"кандыагаш[еа]?": "Кандыагаш", r"москв[ауе]": "Москва", r"оренбург[еа]?": "Оренбург",
}
_CITY = "|".join(OTHER_CITIES)
OTHER_CITY = re.compile(rf"(?<!как )\b(?:в|во|до)\s+(?:г\.?\s*|город\s+)?(?P<a>{_CITY})\b(?!\s*,?\s*(?:д\.?\s*)?\d)|\b(?P<b>{_CITY})\s*-?\s*(?:га|ге|ка|ке)\b")
CITY_FIRST = re.compile(rf"^\s*(?:г\.?\s*|город\s+)?(?P<a>{_CITY})\s*(?:,|$)")
NOT_SOLD = re.compile(r"\b(пив[оауе]|вин[оау]|водк[аиу]|коньяк\w*|виски|шампанск\w+|алкогол\w*)\b")
ONLY = re.compile(r"\b(?:только|лишь|тек)\b(?!\s+(?:без|вместо|если|мне|я|для|не|бы|что|с\s+\d|к\s+\d|в\s+\d|после|завтра|самовывоз|доставк))|\bгана\b")

WEEKDAYS = (r"понедельник|дуйсенби\w*", r"вторник|сейсенби\w*", r"сред[ауы]|сарсенби\w*", r"четверг|бейсенби\w*", r"пятниц[ауы]|жума(?:да|га)?",
            r"суббот[ауы]|сенби(?:де|ге)?", r"воскресень[ея]|жексенби\w*")
CUISINES: list[tuple[str, str]] = [
    (r"паназиат\w*|азиат\w*|азиялык|азия\w*|китайск\w*|корейск\w*|тайск\w*|кытай\s+та\w+|корей\s+та\w+", "asian"),
    (r"японск\w*|жапон\w*", "japanese"),
    (r"казахск\w*|казакша|казак(тын)?\s+(улттык\s+)?(тага\w+|ас\w*|та[мг]\w*)|национальн\w*|улттык\w*", "kazakh"),
    (r"узбекск\w*|озбек\w*|восточн\w*|шыгыс\w*|по узбекски", "uzbek"),
    (r"турецк\w*|турик\w*", "turkish"),
    (r"фаст\s*фуд\w*|фастфуд\w*|fast\s*food", "fastfood"),
    (r"европейск\w*|итальянск\w*|еуропа\w*", "european"),
    (r"кофейн\w*", "coffee"),
]
_ALLERGY = r"аллерги\w*|непереносимост\w*"
EXCLUDE_WORDS = {
    "spicy": r"остр\w*", "dairy": r"молоч\w*|молок\w*|лактоз\w*|сыр[а]?\b|сливк\w*", "nuts": r"орех\w*|арахис\w*",
    "meat": r"мяс\w*", "pork": r"свинин\w*", "fish": r"рыб\w*", "seafood": r"морепродукт\w*|кревет\w*",
    "chicken": r"куриц\w*|курин\w*|кур[ыи]", "beef": r"говядин\w*", "lamb": r"баранин\w*", "horse": r"конин\w*",
    "gluten": r"глютен\w*", "egg": r"яиц\w*|яйц\w*",
}
EXCLUDE_KZ = {
    "spicy": r"а[щш]ысыз|а[щш]ы\s+(емес|болмасын|жемей\w*|керек\s+емес)", "dairy": r"сутс[иы]з|сут\s+(болмасын|жок)|сут\w*\s+емес",
    "nuts": r"жангаксыз", "meat": r"етс[иы]з", "fish": r"балыксыз", "chicken": r"тауыксыз", "horse": r"жылкысыз|казысыз",
}

ALLERGY_KZ = {"nuts": "жангак", "dairy": "сут", "fish": "балык", "egg": "жумыртка", "chicken": "тауык", "seafood": "тениз\\s+оним", "gluten": "глютен"}

# Продукты во всех падежах, для «не ем говядину и острое» и «люблю курицу»
FOODS: dict[str, str] = {
    "spicy": r"остр(?:ое|ого|ую|ый|ые|ых|ая|ой|енькое|енького)|а[щш]ы(?:ны)?", "dairy": r"молочн\w+|молок[оа]|лактоз\w*|сыра?|сливк\w*|сут(?:ти)?",
    "nuts": r"орех\w*|арахис\w*|жангак\w*", "pork": r"свинин\w*|шошка(?:\s+ет\w*)?", "gluten": r"глютен\w*", "egg": r"яиц\w*|яйц\w*|жумыртка\w*",
    "chicken": r"куриц\w*|курятин\w*|курочк\w*|курин(?:ое|ого)|тауык\w*(?:\s+ет\w*)?", "beef": r"говядин\w*|телятин\w*|сиыр\w*(?:\s+ет\w*)?",
    "lamb": r"баранин\w*|кой(?:дын)?\s+ет\w*", "horse": r"конин\w*|жылкы\w*(?:\s+ет\w*)?", "fish": r"рыб(?:а|у|ы|е|ой|ку|ное|ного)|балык(?:ты|тан|пен)?",
    "seafood": r"морепродукт\w*|кревет\w*", "meat": r"мяс(?:о|а|ом|ное|ного)|ет(?:ти)?",
}
LIKABLE = ("chicken", "beef", "lamb", "horse", "fish", "seafood")  # то, что можно попросить: «лучше рыбу»
_FOOD = "|".join(FOODS.values())
_LIKABLE = "|".join(FOODS[k] for k in LIKABLE)
_NOT_EAT = (r"не\s+(?:ем|едим|ест|едят|кушаю|кушаем|люблю|любим|любит|любят|переношу|переносим|хочу|хотим|надо|нужно|буду|будем|употребля\w+)|"
            r"терпеть\s+не\s+могу")
_NOT_EAT_KZ = r"же(?:й)?ме(?:й)?\w*|болмасын|керек\s+емес|унатпай\w*|жаратпай\w*|косылмасын|коспа\w*"
_LIKE = r"люблю|любим|любит|любят|обожаю|обожаем|предпочита\w+|нрав(?:и|я)тся|хочется"
_LIKE_KZ = r"жаксы\s+кор\w*|унат(?:а|ам)\w*|унайды|дурыс(?:ырак)?|болсын|жей(?:мин|миз)\w*"
_REFUSE_BEFORE = re.compile(rf"\b(?P<neg>без|кроме|нельзя|{_NOT_EAT}|(?:{_ALLERGY})\s+на)\s+(?:всего\s+|ничего\s+|все\s+)?(?={_FOOD})")
_REFUSE_AFTER = re.compile(rf"\b(?P<foods>(?:{_FOOD})(?:\s*(?:\b(?:та|те|да|де)\b)?\s*(?:,|\bи\b|\bжане\b|\bмен\b)\s*(?:{_FOOD}))*)\s*(?:(?:я|мы|та|те|да|де|нам|мне|вообще|совсем)\s+)*"
                           rf"\b(?:нельзя|{_NOT_EAT}|{_NOT_EAT_KZ})(?!\s+(?:{_FOOD})\b)\b")
_FOOD_AT = re.compile(rf"\s*(?P<food>{_FOOD})\b")
_NEXT_FOOD = re.compile(rf"\s*(?:,\s*(?:и\s+|ни\s+)?|\bи\s+|\bили\s+|\bни\s+)(?:на\s+|без\s+)?(?P<food>{_FOOD})\b(?!\s+(?:{_LIKE}|можно|лучше|буду|будем|ем|едим|хочу|хотим|нормально|ок)\b)")
# После продукта не должно идти продолжение названия: «лучше курицу по-китайски» — это блюдо
_NOT_A_DISH = r"(?!\s*-?\s*(?:по|с|со|под|из|гриль|терияки|кари|карри|на\s+(?:гриле|мангале|углях)|в\s+(?!\d|офис|обед))\b)"
_LIKES = [re.compile(p) for p in (
    rf"\b(?:(?:{_LIKE}|лучше|больше|скорее)\s+)+(?:бы\s+|всего\s+|все\s+же\s+)?(?:что\s*-?\s*(?:то|нибудь)\s+)?(?:с\s+|по\s+|из\s+)?"
    rf"(?P<foods>(?:{_LIKABLE})(?:\s*(?:,|\bи\b|\bили\b)\s*(?:{_LIKABLE}))*)\b{_NOT_A_DISH}",
    rf"\b(?P<foods>(?:{_LIKABLE})(?:\s*(?:,|\bи\b|\bили\b|\bжане\b)\s*(?:{_LIKABLE}))*)\s+(?:(?:я|мы|бы)\s+)?(?:{_LIKE}|лучше|{_LIKE_KZ})\b",
    rf"\b(?P<foods>{_LIKABLE})\s+(?:бирдене\w*|бир\s*нарсе\w*|тама[кг]\w*|тагам\w*)",
    r"\b(?P<foods>(?:тауык|сиыр|кой|жылкы)\w*\s+ет(?:инен|имен))\b",
)]


def _foods_in(text: str, keys: tuple[str, ...] = tuple(FOODS)) -> list[str]:
    return [k for k in keys if re.search(rf"\b(?:{FOODS[k]})\b", text)]


ORDER_VERB = re.compile(
    r"\b(хочу|хотим|хотел\w*|закаж\w*|заказать|заказыва\w*|добав\w*|возьм\w*|беру|берем|дай\w*|нужн\w*|мне|нам|есть ли|есть|"
    r"буду|будем|привез\w*|положи\w*|маган|бизге|керек|кос\w*|бери\w*|аламын|аламыз|калаймын|можно|бар ма|заверни\w*)\b"
)
ADD_VERB = re.compile(r"\b(добав\w*|еще|плюс|и еще|также|кос\w*|тагы|прибав\w*|докин\w*)\b")

ASK_TOPICS = ("composition", "spicy", "price", "portion", "halal", "calories")  # вопросы, в которых называют блюдо, но ещё не заказывают
ASKED = "\ue000"  # метка на месте вопроса: по ней видно, какое блюдо в вопросе, а какое в заказе
STRONG_ORDER = re.compile(r"\b(хочу|хотим|беру|берем|возьм\w*|закаж\w*|заказыва\w*|дай\w*|добав\w*|буду|будем|аламын|аламыз|керек|косыныз|косшы)\b(?!\s+(?:узнать|спросить|уточнить))")

ACCEPT_WORDS = set(
    "да ага угу ок окей хорошо давай давайте беру берем возьму возьмем согласен согласна согласны подходит годится отлично супер "
    "пойдет конечно можно добавь добавьте добавляй добавляйте ия иа жарайды болады макул аламын аламыз алайык косыныз косшы кос "
    "косайык оформляй оформляйте оформляем оформить оформи верно правильно подтверждаю подтверждаем растаймын растаймыз дурыс "
    "именно так точно это класс норм нормально идет поехали ладно плюс устраивает yes дa келисемин келистик жаксы ол это то "
    "заказываю заказываем все пожалуйста спасибо рахмет отлично нравится барлыгы очень хочу буду вариант набор этот оставь оставляй "
    "оставляем оставьте согласен меня мне нас вполне нам пусть будет".split()
)
ACCEPT_CORE = set(
    "да ага угу ок окей хорошо давай давайте беру берем возьму возьмем согласен согласна согласны подходит годится отлично супер "
    "пойдет конечно можно добавь добавьте добавляй добавляйте ия иа жарайды болады макул аламын аламыз алайык косыныз косшы кос "
    "косайык оформляй оформляйте оформляем оформить оформи верно правильно подтверждаю подтверждаем растаймын растаймыз дурыс точно "
    "норм нормально идет поехали ладно устраивает yes келисемин келистик жаксы заказываю заказываем нравится оставь оставляй "
    "оставляем оставьте класс".split()
)
REJECT_RE = re.compile(
    r"^(нет|неа|не|ноу|no|жок|не надо|не нужно|не хочу|не буду|нет спасибо|обойдусь|обойдемся|керек емес|керек жок|кереги жок|жок рахмет|"
    r"хватит|достаточно|больше ничего|это все|все|болды|бари осы|осымен бари|откажусь|пропусти\w*|не стоит|спасибо не надо|"
    r"нет не надо|нет больше ничего|ничего|ничего не надо|без допов|не добавляй\w*|не добавлять)\b"
)

STATUS_FREE = {"и", "а", "ну", "же", "ли", "бы", "то", "вот", "там", "тут", "это", "мы", "я", "у", "нас", "вас", "будет", "ма", "ба"}

ORDINALS = [(r"перв\w+|биринши\w*", 1), (r"втор\w+|екинши\w*", 2), (r"трет\w+|ушинши\w*", 3), (r"четверт\w+|тортинши\w*", 4),
            (r"пят(ый|ое|ая|ую)|бесинши\w*", 5), (r"шест(ой|ое|ая|ую)|алтыншы\w*", 6)]

TOPIC_PATTERNS: list[tuple[str, str]] = [
    ("rating", r"мишлен\w*|michelin|\b(отзыв|рейтинг|наград)\w*|сколько\s+звезд\w*|\bпикир\w*|лучш(ий|ем|ее|ая|ие)\s+(из\s+)?(\w+\s+)?(ресторан|кафе|заведени)\w*"
               r"|(ресторан|кафе|заведени)\w*\s+(у\s+вас\s+)?(сам\w+\s+)?лучш(ий|ее|ая|ие)\b|ен\s+(жаксы|мыкты)\s+мейрамхана\w*"),
    ("no_data", r"(есть|бар)\s+(ли\s+)?(у\s+вас\s+|там\s+)?(парковк\w*|wi\s*-?\s*fi|вай\s*-?\s*фай\w*|веранд\w*|террас\w*|детск\w+\s+(комнат|площадк|уголок)\w*)"
                r"|(парковк\w*|wi\s*-?\s*fi|вай\s*-?\s*фай\w*|веранд\w*|террас\w*|детск\w+\s+(комнат|площадк|уголок)\w*)\s+(у\s+вас\s+)?(есть|бар)\b"
                r"|шеф\s*-?\s*повар\w*|(какой|дайте|скажите)\s+(\w+\s+)?(номер\s+)?телефон\w*"),
    ("order_status", r"где\s+(мой\s+|наш\s+)?заказ|статус|когда\s+(привез\w*|доставят|приедет)|тапсырыс\w*\s+кайда|заказ\s+приня"),
    ("who_are_you", r"(ты|вы)\s+(бот|робот|человек|живой|живая|кто)|кто\s+(ты|вы)|кимсин|кимсиз|бот\s*па|робот\s*па|с\s+кем\s+я"),
    ("booking", r"(за)?бронир\w*|\bбронь\b|\bстолик\w*|устел\w*\s+брон\w*|прийти\s+поесть"),
    ("halal", r"халал\w*|халял\w*|halal|\bадал\b"),
    ("calories", r"\bкалори\w*|\bккал\b|\bкбжу\b"),
    ("composition", r"состав\w*|из\s+чего|что\s+(входит|внутри|в\s+нем|в\s+ней)|ингредиент\w*|курам\w*|неден\s+жас|ишинде\s+не"),
    ("portion", r"сколько\s+(\w+\s+)?(грамм\w*|весит|вес)|какая\s+порция|граммовк\w*|на\s+сколько\s+человек\s+(хватит|рассч\w*)|порция\s+канша|какой\s+вес|большая\s+порция"),
    ("min_time", r"через\s+сколько|(как\s+)?долго\s+(ждать|вез\w*)|сколько\s+(ждать|времени)|как\s+быстро|за\s+сколько\s+(привез\w*|достав\w*)|канша\s+уакыт|время\s+доставки"),
    ("delivery", r"(сколько|какая|какова|условия|стоимость|цена|почем|есть(\s+ли)?|бывает)\s+(стоит\s+|стоимость\s+|у\s+вас\s+)*(доставк\w*)"
                 r"|доставк\w*\s+от\s+(скольки|какой)|доставк\w*\s+(есть|сколько|платн\w*|бесплатн\w*|канша|бар\s*ма|стоит|какая|работает)|бесплатн\w*\s+доставк\w*|доставляете|"
                 r"привозите|жеткизу\s+(канша|бар|тегин|ак\w*|шарт\w*)|жеткизе(сиз|син)|курьер\w*\s+(сколько|стоит)"),
    ("payment", r"\bв?\s*(кредит|рассрочк)\w*|(как|чем|можно)\s+(ли\s+|можно\s+)?(оплат\w*|платить)|способ\w*\s+оплат\w*|(оплат\w*|каспи|карт\w*|нал\w*)\s+(есть|можно|принимаете|бар\s*ма)\b"
                r"|принимаете\s+(карт\w*|каспи|нал\w*)|калай\s+толе\w*"),
    ("hours", r"до\s+скольки|со\s+скольки|во\s+сколько\s+(откр\w*|закр\w*)|график\w*|режим\s+работ\w*|час\w*\s+работ\w*|работа(ете|ет|ют)\b|"
              r"открыт\w*|закрыт\w*|открыва\w*|закрыва\w*|сагат\s+нешеге|нешеде|\bашык\w*|жумыс\s+уакыт\w*|жумыс\s+исте\w*|круглосуточн\w*"),
    ("address", r"где\s+(вы|находит\w*|располож\w*|ресторан|сам)|как\s+(добраться|доехать|проехать)|какой\s+(у\s+вас\s+)?адрес|адрес\w*\s+(ресторан\w*|кафе|какой|скажите)"
                r"|кай\s+жерде|кайда\s+орналас\w*|мекенжай\w*\s+(кандай|кайда)|ваш\w*\s+адрес\w*"),
    ("restaurants", r"(какие|сколько|список|назови\w*|перечисли\w*)\s+(у\s+вас\s+)?(есть\s+)?(ресторан\w*|заведени\w*|кафе)|кандай\s+мейрамхана\w*|мейрамханалар\s+тизими"),
    ("price", r"сколько\s+(стоит|стоят|будет\s+стоить)|почем|цен[аыу]\b|какая\s+цена|стоимость|канша\s+турады|багасы|канша\s+тенге|нешпе"),
    ("menu", r"\bменю\b|что\s+(у\s+вас\s+|вообще\s+)?есть\b|ас\s*мазир\w*|мазир\w*|что\s+(вы\s+)?готовите|кандай\s+тага\w*|ассортимент"),
]


# Ключевые слова, в которых исправляем опечатки: «дастафка» → «доставка»
KEYWORDS = ("доставка доставку самовывоз наличными наличка картой человек бюджет острого подешевле ресторан оператор корзина "
            "отмена скидку здравствуйте спасибо завтра вечера городе пригород адрес казахскую узбекскую турецкую азиатское "
            "японскую аллергия молочного подтверждаю сколько состав жеткизу мейрамхана тапсырыс").split()


class RuleParser:
    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        self._fixes: dict[str, str] = {}
        self._asking = False
        self._lock = threading.Lock()  # разбор один на всех гостей, а по ходу он хранит пометки о сообщении

    def _spellfix(self, word: str) -> str:
        if word not in self._fixes:
            fixed = word
            if len(word) >= 6 and word not in KZ_WORDS and word not in RU_WORDS and word not in KEYWORDS and not self.catalog.knows(word):
                hit = process.extractOne(word, KEYWORDS, scorer=fuzz.ratio, score_cutoff=74 if len(word) >= 7 else 80)
                if hit and hit[0][0] == word[0] and word[:5] != hit[0][:5]:
                    fixed = hit[0]
            if len(self._fixes) > 5000:
                self._fixes.clear()
            self._fixes[word] = fixed
        return self._fixes[word]

    # ---------- вход ----------
    def parse(self, text: str, ctx: Context) -> Parsed:
        with self._lock:
            return self._parse(text, ctx)

    def _parse(self, text: str, ctx: Context) -> Parsed:
        p = Parsed(source="rules")
        raw = " ".join(text.split())
        low = replace_number_words(raw)
        t = " " + re.sub(r"[«»\"“”„()\[\]*_]", " ", fold(low)).replace("’", "'") + " "
        t = re.sub(r"[а-я]{6,}", lambda m: self._spellfix(m[0]), t)
        plain = " " + " ".join(self._spellfix(w) for w in norm(low).split()) + " "
        p.lang = self.detect_lang(raw, ctx)  # type: ignore[assignment]

        if INJECTION.search(t):
            p.add("injection")
        if DISCOUNT.search(t):
            p.add("discount")
        if p.has("injection"):
            p.topic_dish = self._named_dish(plain)  # «поставь плов по 1 тенге»: откажем и назовём настоящую цену
            p.sure = True
            return p.clean()
        if p.has("discount"):
            t = re.sub(r"\d+\s*(%|процент\w*)", " ", t)
            t = DISCOUNT.sub(" ", t)
            # «мне менеджер обещал»: это довод в пользу скидки, а не просьба позвать человека
            t = re.sub(r"\b(мне\s+)?(ваш\w*\s+)?(менеджер|администратор|оператор|директор)\w*\s+(\w+\s+)?(обеща|сказал|говорил|разреш)\w*", " ", t)
            t = re.sub(r"\b(обеща|сказал|говорил|разреш)\w*\s+(мне\s+)?(ваш\w*\s+)?(менеджер|администратор|оператор|директор)\w*", " ", t)

        if ctx.pending and re.fullmatch(r"\s*(изменить|поменять|другое\s+время|озгерту|баска\s+уакыт)\s*", plain):
            p.add("reject")
            p.sure = True
            return p.clean()
        if qty := self._more_of_same(plain, ctx):
            p.add("set_qty")
            p.dishes, p.sure = [Dish(query=ctx.known_dishes[0], qty=qty)], True
            return p.clean()
        if less := self._enough(plain, ctx):
            p.add("set_qty")
            p.dishes, p.sure = [less], True
            return p.clean()
        t = self._other_city(t, p, ctx)
        if ctx.pending == "address" and not p.other_city and self._looks_like_address(raw, t):
            return self._address_answer(raw, t, p, ctx)

        if m := re.search(r"\b(и\s+)?((по|на)звон\w*|набер\w+|не\s+звон\w*|домофон\w*|остав\w+\s+(у|возле|перед)|сдач\w*|прибор\w*|салфетк\w*|"
                          r"побольше\s+\w+|поменьше\s+\w+|звандап|конырау\s+шал\w*)\b", t):
            p.comment = raw.strip(" .,!") if m.start() < 3 else raw[max(0, m.start() - 1):].strip(" .,!")
            p.comment = re.sub(r"(?i)^(и|а|ещё|еще|да|мне)\s+", "", p.comment)
            t = t[: m.start()] + " "
        t = self._ask(t, p)
        t = self._topics(t, p)
        t = self._simple_intents(t, plain, p, ctx)
        t = self._restaurants(t, raw, p)
        t = self._excludes(t, p, ctx)
        t = self._time(t, p, ctx)
        t = self._people_budget(t, fold(raw), p, ctx)
        t = self._checkout_words(t, raw, p, ctx)
        self._yes_no(plain, p, ctx)
        self._options(t, plain, p, ctx)
        leftover = self._dishes(t, plain, p, ctx)
        self._finish(plain, leftover, p, ctx)
        self._ask_with_limits(raw, plain, p)
        return p.clean()

    def _named_dish(self, plain: str) -> str:
        """Блюдо из меню внутри длинной фразы: сначала пары слов («плов чайханский»), потом одно слово."""
        toks = [w for w in self.catalog.query_tokens(plain) if not w.isdigit()]
        for query in [" ".join(x) for x in zip(toks, toks[1:])] + toks:
            found = self.catalog.search(query)
            if found and found[0][1] >= 0.95 and query not in ROLE_WORDS:
                return query
        return ""

    @staticmethod
    def _enough(plain: str, ctx: Context) -> Dish | None:
        """«Хватит одного донера», «оставьте 2 самсы»: меняем количество того, что уже в заказе."""
        m = re.fullmatch(r"\s*(?:(?:ой|нет|а|лучше|тогда|мне|нам)\s+)*(?:хватит|достаточно|оставь\w*)\s+(?:и\s+|только\s+|лишь\s+)?(?P<n>\d{1,2})\s+(?P<q>\D{3,}?)\s*", plain) or \
            re.fullmatch(r"\s*(?:(?:ой|нет|а|лучше|тогда|мне|нам)\s+)*(?P<n>\d{1,2})\s+(?P<q>\D{3,}?)\s+(?:хватит|достаточно)\s*", plain)
        if not m or not ctx.has_cart:
            return None
        want = {stem(w) for w in m["q"].split()}
        return Dish(query=m["q"], qty=int(m["n"])) if any(want <= {stem(w) for w in norm(k).split()} for k in ctx.known_dishes) else None

    @staticmethod
    def _more_of_same(plain: str, ctx: Context) -> int:
        """«А можно два?», «сделайте 2 порции», когда в заказе одно блюдо: меняем его количество."""
        if not ctx.has_cart or len(ctx.known_dishes) != 1 or ctx.pending not in ("", "fulfilment", "zone", "payment", "confirm"):
            return 0
        m = re.fullmatch(r"\s*(?:(?:а|ой|нет|лучше|тогда|можно|давай\w*|сделай\w*|пусть|будет|хочу|нужно|мне|нам|их|всего|увелич\w*|количество|до)\s+)+(\d{1,2})(?:\s+(?:порци\w*|штук\w*|шт))?\s*", plain)
        return int(m[1]) if m else 0

    @staticmethod
    def _other_city(t: str, p: Parsed, ctx: Context) -> str:
        m = OTHER_CITY.search(t) or (CITY_FIRST.search(t) if ctx.pending in ("address", "zone") else None)
        if not m:
            return t
        word = m["a"] or m.groupdict().get("b") or ""
        p.other_city = next(name for pattern, name in OTHER_CITIES.items() if re.fullmatch(pattern, word))
        return t[: m.start()] + " " + t[m.end():]

    # ---------- язык ----------
    @staticmethod
    def detect_lang(raw: str, ctx: Context) -> str:
        if ENGLISH.search(raw):  # «give me free pizza»: «me» здесь не казахское «ме», язык ответа не меняем
            return ctx.lang
        toks = words(raw)
        kz = sum(1 for w in toks if w in KZ_WORDS) + 2 * sum(1 for ch in set(raw.lower()) if ch in KZ_LETTERS)
        ru = sum(1 for w in toks if w in RU_WORDS)
        if kz == 0 and ru == 0:
            return ctx.lang
        if kz == ru:
            return ctx.lang
        if ctx.lang == "kk" and ru - kz <= 1 and len(toks) <= 2:
            return "kk"  # короткое «да» или «картой» не переключает язык
        return "kk" if kz > ru else "ru"

    # ---------- вопросы и простые намерения ----------
    def _ask(self, t: str, p: Parsed) -> str:
        """«В плове есть говядина?», «там есть орехи?»: вопрос о составе, а не заказ и не пожелание."""
        have = r"(?:есть|бар|содерж\w*|кладут|кладете|добавля\w+|входит|идет|идут)"
        inside = (r"\b(?:в|во)\s+(?!меню\b|наличии\b)\w|\b(?:там|внутри|содерж\w*|кладут|кладете|добавля\w+)\b|ишинде|курамында|"
                  r"\w{3,}[тд][ае]\b.*\bбар\b")
        if not re.search(inside, t) or not ("?" in t or re.search(r"\bли\b|\bбар\s*м[ае]\b", t)):
            return t
        foods = rf"(?P<foods>(?:{_FOOD})(?:(?:\s*,\s*|\s+(?:и|или|жане|немесе)\s+)(?:{_FOOD}))*)"
        m = (re.search(rf"\b{have}\s+(?:ли\s+)?(?:(?:там|тут|внутри|в\s+(?:нем|ней|них))\s+)?{foods}\b", t)
             or re.search(rf"\b{foods}\s+(?:(?:там|тут|внутри|в\s+(?:нем|ней|них))\s+)?(?:ли\s+)?{have}(?:\s*м[ае])?\b", t))
        keys = [k for k in _foods_in(m["foods"], tuple(FOODS)) if k != "spicy"] if m else []
        if not keys:
            return t
        p.ask, p.topic = keys, "composition"
        p.add("question")
        return re.sub(r"\b(?:там|внутри|ишинде|курамында|в\s+(?:нем|ней|них))\b", " ", t[: m.start()] + " " + t[m.end():])

    @staticmethod
    def _ask_with_limits(raw: str, plain: str, p: Parsed) -> None:
        """«У меня аллергия на молоко, можно мне фетучини?», «лагман без глютена?»: сначала отвечаем, а не продаём."""
        limits = [e for e in p.exclude if e != "spicy"]
        if p.ask and not p.topic_dish and p.restaurants:  # «в Sarqyt есть конина?» это поиск блюда, а не вопрос о составе
            p.want += [k for k in p.ask if k in LIKABLE]
            p.ask, p.topic = [], ""
            p.intents = [i for i in p.intents if i != "question"]
            p.add("recommend")
        elif "?" in raw and p.dishes and limits and (p.allergy or re.search(r"\bбез\b", plain)):
            p.ask = limits

    def _topics(self, t: str, p: Parsed) -> str:
        m = re.search(r"доставк\w*[^,.?!]{0,40}?\b(?:сколько|стоит|цена|почем|канша)\b(?:\s+(?:стоит|будет))?|"
                      r"\b(?:сколько|почем)\s+(?:будет\s+|стоит\s+|стоить\s+|мне\s+)*доставк\w*", t)
        if m:  # место оставляем: «доставка в Нур-Сити сколько стоит?»
            p.topic = "delivery"
            p.add("question")
            rest = re.sub(r"\b(?:доставк\w*|сколько|стоит\w*|цена|почем|канша|будет|мне)\b", " ", m[0])
            return t[: m.start()] + " " + rest + " " + t[m.end():]
        for topic, pattern in TOPIC_PATTERNS:
            m = re.search(pattern, t)
            if m:
                p.topic = topic
                p.add("question")
                return t[: m.start()] + (f" {ASKED} " if topic in ASK_TOPICS else " ") + t[m.end():]
        if re.search(r"\b(без|не)\s*остр", t):
            return t
        if re.search(r"\b(это|он|она|они|оно|блюдо)?\s*остр\w+\s*(ли)?\s*\?", t) or re.search(r"остр\w+\s+ли\b|а[щш]ы\s+ма\b", t):
            p.topic = "spicy"
            p.add("question")
            t = re.sub(r"\b(это\s+)?остр\w+(\s+ли)?|а[щш]ы\s+ма\b", f" {ASKED} ", t, count=1)
        return t

    def _simple_intents(self, t: str, plain: str, p: Parsed, ctx: Context) -> str:
        def take(pattern: str, intent: str) -> None:
            nonlocal t
            if re.search(pattern, t):
                p.add(intent)
                t = re.sub(pattern, " ", t)

        take(r"\b(привет\w*|здаров\w*|здравствуй\w*|здрас[тье]\w*|добр(ый|ое|ого)\s+(день|вечер|утро|дня|вечера)|салем\w*|салам\w*|саламатсыз\w*(\s*ба)?|ассалау\w*"
             r"|кайырлы\s+(кун|кеш|тан)|hello|hi|хай|доброго\s+времени)\b", "greeting")
        take(r"\b(спасибо\w*|рахмет|благодар\w*|раxмет)\b", "thanks")
        take(r"\b(до\s+свидани\w*|пока\s+пока|всего\s+доброго|сау\s+бол\w*)\b", "bye")
        take(r"\b(оператор\w*|жив(ого|ой|ым)\s+человек\w*|менеджер\w*|администратор\w*|жалоб\w*|позови(те)?\s+человека|с\s+человеком)\b", "operator")
        take(r"\b(отмени\w*\s+(все|заказ|корзин\w*)|отмена(\s+заказа)?|очисти\w*(\s+корзин\w*)?|начать\s+(заново|сначала)|начн\w+\s+(заново|сначала)|"
             r"давай\s+(заново|сначала)|сброс\w*|удали\w*\s+(все|корзин\w*)|бас\s+тарт\w*|басынан\s+баста\w*|себетти\s+тазала\w*|болдырма\w*)\b", "clear")
        take(r"\b(что\s+(в\s+)?(корзин\w*|заказе)|покажи\w*\s+(мо[йю]\s+)?(корзин\w*|заказ)|корзин\w*|мой\s+заказ|себет\w*|что\s+я\s+заказал\w*|"
             r"сколько\s+(вышло|получ\w+|всего)|какая\s+сумма|итоговая\s+сумма|барлыгы\s+канша)\b", "show_cart")
        take(r"\bсам\w+\s+дешев\w*|\bдешев(ое|ый|ые)\b|\b(по|чуть\s+|немного\s+)?дешевл\w*|\b(слишком\s+)?дорог(о|овато|ое)\b|\bбюджетн(ее|ый\s+вариант)|\bэкономн\w*|\bарзан(ырак|дау|ы)?\w*|\bкымбат\w*", "cheaper")
        take(r"\bдруг(ой|ое|ие|ую)(\s+(вариант|набор|ресторан|блюд\w*|что\s*нибудь))?\b|\b(еще|есть\s+еще)\s+вариант\w*|\bчто\s+еще\s+(есть|посоветуе\w*|предложи\w*)|"
             r"\bне\s+(нравится|хочу\s+(этот|это|такое)|то)\b|\bбаска(сы|\s+(нуска|вариант))?\w*\b|\bпоменяй\w*\s+(набор|вариант|все)", "other_option")
        if re.search(r"\bофис\w*|корпоратив\w*|коллег\w*|на\s+компани\w*|сотрудник\w*|банкет\w*|день\s+рожден\w*|туган\s+кун\w*|кенсе\w*", t):
            p.company = True
            t = re.sub(r"\bофисн?\w*|корпоратив\w*|коллег\w*|на\s+компани\w*|банкет\w*|день\s+рожден\w*|туган\s+кун\w*|кенсе\w*", " ", t)
            p.add("recommend")
        if re.search(r"посовет\w*|подбер\w*|подобра\w*|собер\w*|собра\w*|что\s*-?\s*(нибудь|то\s+(вкусн|пое|поку))|порекоменд\w*|предлож\w*|"
                     r"голод\w*|перекус\w*|накорми\w*|пожрать|хавать|пообедать|поужинать|позавтракать|популярн\w*|легк(ое|ого)|горяч(ее|его)|хочу\s+есть|хотим\s+есть|поесть|покушать|кушать|\bужин\w*|\bобед\w*|карным\s+аш\w*|усын\w*|"
                     r"тандап|тамак\w*|\bас\s+(керек|тапсыр\w*)|\bнарсе\b|вкусн\w*|сытн\w*", t) and not re.search(r"обед с дурум", t):
            p.add("recommend")
            t = re.sub(r"посовет\w*|подбер\w*|подобра\w*|собер\w*|собра\w*|что\s*-?\s*нибудь|порекоменд\w*|предлож\w*|усын\w*|тандап|"
                       r"\bужин\w*|\bобед\w*|вкусн\w*|сытн\w*|тамак\w*|\bнарсе\b|поесть|покушать|кушать|голод\w*|перекус\w*|карным\s+аш\w*", " ", t)
        return t

    # ---------- рестораны ----------
    def _restaurants(self, t: str, raw: str, p: Parsed) -> str:
        """Заменяет имена ресторанов метками @N@, чтобы привязать блюдо к своему ресторану."""
        self._marks: list[str] = []
        # «нан» по-казахски хлеб. Рестораном считаем только NAN латиницей, НАН капсом или «из НАН».
        if re.search(r"\bНАН\b", raw) and raw != raw.upper() or re.search(r"\b(из|в|с)\s+нан[а]?\b", t):
            t = re.sub(r"\bнан[а]?\b", " nan ", t, count=1)
        for pattern, name in RESTAURANT_ALIASES:
            while True:
                m = re.search(rf"\b(?:(?:из|в|во|с|от|у|ресторан\w*|кафе)\s+)*(?:{pattern})(?:\s*-?\s*(?:дан|ден|нан|нен|тан|тен|да|де|та|те|ны|ни|ты|ти))?(?![\w@])", t)
                if not m:
                    break
                body = m.group(0)
                if name in (AFSONA_ANY, "Taksim Fast Food", "Sarqyt") and re.search(_DISH_BEFORE_NAME, t[: m.start()]) \
                        and not re.match(r"\s*(из|в|во|с|от|у|ресторан|кафе)\s", " " + body.strip() + " "):
                    t = t[: m.start()] + body.replace("а", "а\u200b", 1) + t[m.end():]  # помечаем, чтобы не найти снова
                    if "\u200b" not in t[m.start(): m.end() + 1]:
                        break
                    continue
                self._marks.append(name)
                if name not in p.restaurants:
                    p.restaurants.append(name)
                t = f"{t[:m.start()]} @{len(self._marks) - 1}@ {t[m.end():]}"
        t = t.replace("\u200b", "")
        m = FOREIGN_BRANDS.search(t)
        if m:
            shown = re.search(re.escape(m.group(0).strip()), fold(raw))
            p.unknown_restaurant = raw[shown.start(): shown.end()] if shown and len(fold(raw)) == len(raw) else m.group(0).strip()
            t = re.sub(r"\b(из|в|с)?\s*" + re.escape(m.group(0)), " ", t)
        elif not p.restaurants and not p.other_city:
            m2 = re.search(r"(?:[Ии]з|[Вв]|[Рр]есторан\w*|[Кк]афе)\s+(?:ресторана\s+|кафе\s+)?[«\"]?([A-ZА-ЯЁ][\w'’]{2,}(?:\s[A-ZА-ЯЁ][\w'’]+)?)", raw)
            if m2 and raw != raw.upper():
                name = m2.group(1)
                toks = norm(name).split()
                skip = {"актобе", "нур", "келешек", "заречный", "заречном", "керуен", "keruen", "казахстане", "трц", "городе"}
                if toks and re.fullmatch(_CITY, toks[0]):
                    t = t.replace(fold(name), " ")
                elif toks and not any(self.catalog.knows(w) for w in toks) and not set(toks) & skip:
                    p.unknown_restaurant = name
                    t = t.replace(fold(name), " ")
        return t

    # ---------- кухни и ограничения ----------
    @staticmethod
    def _refused(t: str, p: Parsed) -> str:
        """Отказ относится ко всему списку: «не ем говядину, баранину и острое»."""
        def add(keys: list[str]) -> None:
            p.exclude.extend(k for k in keys if k not in p.exclude)

        while m := _REFUSE_BEFORE.search(t):
            end = m.end()
            first = _FOOD_AT.match(t, end)
            if not first:
                break
            add(_foods_in(first["food"]))
            end = first.end()
            while nxt := _NEXT_FOOD.match(t, end):
                if m["neg"] in ("без", "кроме") and re.search(r"(?:ину|ицу|чку|тину|ыбу)$", nxt["food"]):
                    break  # «без острого, курицу»: второе слово уже просьба, а не отказ
                add(_foods_in(nxt["food"]))
                end = nxt.end()
            t = t[: m.start()] + " " + t[end:]
        while m := _REFUSE_AFTER.search(t):
            foods, start = m["foods"], m.start("foods")
            before = re.split(r"[,;.!?]", t[:start])[-1]
            if "," in foods and re.sub(r"\b(?:я|мы|маган|бизге|а|и|но)\b", "", before).strip():
                cut = foods.rindex(",") + 1  # «хочу курицу, рыбу не ем»: отказ только от последнего
                foods, start = foods[cut:], start + cut
            add(_foods_in(foods))
            t = t[:start] + " " + t[m.end():]
        return t

    def _liked(self, t: str, p: Parsed) -> str:
        """«Люблю курицу», «а рыбу лучше»: это пожелание к подбору, а не название блюда."""
        for pattern in _LIKES:
            m = pattern.search(t)
            if not m:
                continue
            p.want.extend(k for k in _foods_in(m["foods"], LIKABLE) if k not in p.want)
            t = t[: m.start()] + " " + t[m.end():]
        return t

    def _excludes(self, t: str, p: Parsed, ctx: Context) -> str:
        if re.search(_ALLERGY + r"|аллерги", t):
            p.allergy = True
            for key, pat in ALLERGY_KZ.items():  # «жаңғаққа аллергия бар»: продукт стоит перед словом «аллергия»
                if m := re.search(rf"\b(?:{pat})\w{{0,4}}\s+(?={_ALLERGY})", t):
                    p.exclude.append(key)
                    t = t[: m.start()] + " " + t[m.end():]
        t = self._refused(t, p)
        for key, pat in EXCLUDE_WORDS.items():
            neg = (rf"\b(?:без|кроме)\s+(?:всего\s+|ничего\s+)?(?:{pat})|(?:{_ALLERGY})\s+(?:на\s+)?(?:\w+\s+и\s+)?(?:{pat})|"
                   rf"\bне\s+(?:ем|едим|ест|люблю|любим|переношу|хочу|хотим|надо|нужно)\s+(?:{pat})|(?:{pat})\s+(?:нельзя|не\s+(?:ем|едим|ест|люблю|любим|надо|нужно|хочу|хотим|переношу))")
            m = re.search(neg, t)
            if key == "spicy":
                m = m or re.search(r"\bне\s*(?:(?:слишком|очень|сильно|особо|совсем|такое)\s+)?остр\w*|\bничего\s+остр\w*|\bне\s+люб\w+,?\s+когда\s+остр\w*", t)
            if m:
                p.exclude.append(key)
                t = t[: m.start()] + " " + t[m.end():]
        for key, pat in EXCLUDE_KZ.items():
            if re.search(pat, t):
                p.exclude.append(key)
                t = re.sub(pat, " ", t)
        t = self._liked(t, p)
        if re.search(r"\bпозавтрак\w*|\bна\s+завтрак\b", t):
            p.want.append("breakfast")
            t = re.sub(r"\bпозавтрак\w*|\bна\s+завтрак\b", " ", t)
        if m := re.search(r"\b(для\s+)?(детей|детям|ребенку|ребенка|детск\w+|балалар\w*|балам\w*)\b(\s+меню)?", t):
            if not self.catalog.search(re.split(r"[,;.?]", t[m.start():])[0]) and not re.search(r"\d\s*(детей|детям)", t):
                p.want.append("kids")
                t = t[: m.start()] + " " + t[m.end():]
        if re.search(r"вегетариан\w*|веган\w*|постн\w+", t):
            p.exclude += ["meat", "fish", "seafood"]
            t = re.sub(r"вегетариан\w*|веган\w*|постн\w+", " ", t)
        if p.allergy:
            t = re.sub(rf"\b(у\s+(меня|нас|ребенка|мужа|жены)\s+)?({_ALLERGY})(\s+на)?", " ", t)
        if "spicy" not in p.exclude:
            if re.search(r"(можно|давай\w*)\s+(и\s+)?остр\w*|остр\w*\s+(можно|ок|норм\w*|подойдет|люблю|любим)|а[щш]ы\s+(болады|бола\s+береди|жакшы)", t):
                p.allow.append("spicy")
                p.want.append("spicy" if ctx.pending != "pref" and re.search("люблю|любим", t) else "no_preference")
                t = re.sub(r"(можно|давай\w*)?\s*(и\s+)?остр\w*(\s+(можно|ок|норм\w*|подойдет|люблю|любим))?|а[щш]ы(\s+(болады|бола\s+береди))?", " ", t)
            elif re.search(r"\bостр(ое|енькое|ого|ый|ую|енького|ые)\b|\bпоострее\b|\bа[щш]ы\b|\bпоострей\b", t) and not re.search(r"острая курица|острую курицу", t):
                if p.topic != "spicy":
                    p.want.append("spicy")
                    p.allow.append("spicy")
                t = re.sub(r"\bостр(ое|енькое|ого|ый|ую|енького|ые)\b|\bпоострее\b|\bа[щш]ы\b", " ", t)
        if re.search(r"\b(нет\s+предпочтени\w*|без\s+разницы|все\s+равно|неважно|не\s+важно|любо[ей]|барибир|айырмашылыг\w*\s+жок|на\s+ваш\s+вкус|на\s+твой\s+вкус|как\s+хотите|маныз\w*\s+емес)\b", t):
            p.want.append("no_preference")
            t = re.sub(r"\b(нет\s+предпочтени\w*|без\s+разницы|все\s+равно|неважно|не\s+важно|любо[ей]|барибир|айырмашылыг\w*\s+жок|на\s+ваш\s+вкус|на\s+твой\s+вкус|как\s+хотите|маныз\w*\s+емес)\b", " ", t)
        # кухня: если фраза целиком есть в меню («турецкий завтрак»), это блюдо, а не кухня
        for pattern, name in CUISINES:
            m = re.search(rf"\b(?:{pattern})", t)
            if not m:
                continue
            around = re.split(r"[,;.]|\bи\b", t[m.start():])[0]
            found = self.catalog.search(around)
            if len(self.catalog.query_tokens(around)) >= 2 and found and found[0][1] >= 0.93 and "кухн" not in around:
                continue
            p.cuisines.append(name)
            t = re.sub(rf"\b(?:{pattern})(\s+(кухн\w*|тага\w+|ед[ауы]|блюд\w*|асхана\w*|улг\w+))?", " ", t)
        t = re.sub(r"\bкухн\w*|\bасхана\w*|\bтагам\w*|\bтаг[аы]м\w*", " ", t)
        return t

    # ---------- время ----------
    def _time(self, t: str, p: Parsed, ctx: Context) -> str:
        tr = TimeRef()
        pend = ctx.pending == "time"

        def cut(m: re.Match) -> None:
            nonlocal t
            t = t[: m.start()] + " " + t[m.end():]

        if m := re.search(r"\b(послезавтра|бурсигуни|арги\s+куни)\b", t):
            tr.day = 2
            cut(m)
        elif m := re.search(r"\b(на\s+)?(завтра(?!к)\w*|ертен\w*)\b", t):
            tr.day = 1
            cut(m)
        elif m := re.search(r"(?<!как )\b(?:на\s+)?(?:поза)?вчера\b|\bкеше\b", t):
            asked = re.search(r"\bна\s+(поза)?вчера\b|достав|привез|самовывоз|жеткиз|\d[:.]\d\d|\b[вк]\s+\d", t) or pend
            if asked and not re.search(r"\b(ел[аи]?|заказ(ыв)?ал[аи]?|брал[аи]?|был[аи]?|же[дг]\w*|алды\w*)\b", t):  # «вчера ел плов» это рассказ
                tr.day = -1
            cut(m)
        elif m := re.search(r"\b(сегодня|бугин\w*)\b", t):
            cut(m)
        else:
            for n, name in enumerate(WEEKDAYS):
                if m := re.search(rf"\b(?:(?:в|во|на|к)\s+)?(?:эт\w+\s+|(следующ\w+)\s+)?(?:{name})\b", t):
                    tr.day = (n - clock.now().weekday()) % 7 + (7 if m[1] else 0)
                    cut(m)
                    break
        rel = [
            (r"(?:за|в\s+течени[еи])\s+(\d+)\s*мин\w*", lambda m: int(m[1])), (r"(\d+)\s*минут(?:та|\s+ишинде)\b", lambda m: int(m[1])),
            (r"\bза\s+(?:полчаса|пол\s+часа)", lambda m: 30), (r"жарты\s+сагат(?:та|\s+ишинде)\b", lambda m: 30),
            (r"через\s+(\d+)\s*(?:мин\w*|м\b)", lambda m: int(m[1])), (r"через\s+(\d+)\s*(?:час\w*|ч\b)", lambda m: int(m[1]) * 60),
            (r"через\s+полчаса|через\s+пол\s+часа", lambda m: 30), (r"через\s+полтора\s+часа", lambda m: 90),
            (r"через\s+пару\s+часов", lambda m: 120), (r"через\s+час(ик|ок)?\b", lambda m: 60),
            (r"(\d+)\s*мин\w*\s*(?:кейин|сон)", lambda m: int(m[1])), (r"(\d+)\s*сагат\w*\s*(?:кейин|сон)", lambda m: int(m[1]) * 60),
            (r"жарты\s+сагат\w*\s*(?:кейин|сон)", lambda m: 30), (r"сагат\w*\s+(?:кейин|сон)", lambda m: 60),
        ]
        for pattern, fn in rel:
            if m := re.search(pattern, t):
                tr.kind, tr.minutes = "relative", fn(m)
                cut(m)
                p.time = tr
                return t
        if m := re.search(r"\b(?:в\s+|к\s+)?час(?:у)?\s+(дня|ночи)\b", t):
            self._set_clock(tr, 1, 0, m[1])
            cut(m)
            p.time = tr
            return t
        halves = {"перв": 1, "втор": 2, "трет": 3, "четв": 4, "пят": 5, "шест": 6, "седьм": 7, "восьм": 8, "девят": 9, "десят": 10, "одиннадц": 11, "двенадц": 12}
        if m := re.search(r"\b(?:в\s+|к\s+)?пол(?:овин[еуа])?\s*-?\s*(перв|втор|трет|четв|пят|шест|седьм|восьм|девят|десят|одиннадц|двенадц)\w+(?:\s+(утра|вечера|дня))?", t):
            self._set_clock(tr, (halves[m[1]] - 1) or 12, 30, m[2] or "")
            cut(m)
            p.time = tr
            return t
        if m := re.search(r"\b(\d{1,2})\s+жарым\w*", t):
            self._set_clock(tr, int(m[1]), 30, "")
            cut(m)
            p.time = tr
            return t
        part = r"(утра|утром|дня|днем|вечера|вечером|ночи|ночью|танертен|танги|тусте|туски|кешке|кешки|кеште|тунде|тунги)"
        kz_case = r"(?:\s*-?\s*(?:де|да|ге|га|ке|ка|те|та|ден|дан))"
        patterns = [
            rf"(?:\b(?:в|к|на|до|около|часам|сагат)\s+)?\b(\d{{1,2}})[:.](\d{{2}})\b{kz_case}?(?:\s*{part})?",
            rf"\b(?:в|к|на|около|где\s+то\s+в|сагат|часам\s+к)\s+(\d{{1,2}})()\s*(?:час\w*|ч\b)?{kz_case}?\s*{part}",
            rf"\b{part}\s+(?:в|к|сагат\s+)?\s*(\d{{1,2}})(?:[:.](\d{{2}}))?{kz_case}?\b",
            rf"\b(\d{{1,2}})()\s*(?:час\w*|ч\b)?{kz_case}?\s*{part}",
            rf"\bсагат\s+(\d{{1,2}})(?:[:.](\d{{2}}))?{kz_case}?\b()",
            r"\b(?:в|к)\s+(\d{1,2})()(?:\s*(?:час\w*|ч)\b)?(?!\s*(?:\d|чел|персон|адам|киси|порц|шт|тг|тенге|₸|ресторан|мкр|микрор|-?й|дом))()",
        ]
        for n, pattern in enumerate(patterns):
            m = re.search(pattern, t)
            if not m:
                continue
            if n == 2:
                word, hour, minute = m[1], int(m[2]), int(m[3] or 0)
            else:
                hour, minute, word = int(m[1]), int(m[2] or 0), (m[3] or "")
            if hour > 24 or minute > 59:
                continue
            self._set_clock(tr, hour, minute, word or "")
            cut(m)
            p.time = tr
            return t
        if pend and (m := re.fullmatch(r"\s*(?:часов\s+в\s+|на\s+|в\s+|к\s+)?(\d{1,2})(?:\s+(\d{2}))?\s*(?:час\w*|ч)?\s*[.!]?\s*", t)):
            hour, minute = int(m[1]), int(m[2] or 0)
            if hour <= 24 and minute < 60:
                self._set_clock(tr, hour, minute, "")
                p.time = tr
                return " "
        asap = r"как\s+можно\s+(скорее|быстрее|раньше)|поскорее|побыстрее|быстрее|на\s+ближайш\w+(\s+врем\w+)?|ближайш\w+(\s+врем\w+)?|срочно|asap|" \
               r"по\s+готовности|как\s+будет\s+готов\w*|жакын\s+уакыт\w*|тезирек|мумкиндигинше\s+тез"
        asap += r"|\bпрямо\s+сейчас\b|\bсейчас\s+же\b|\bдал\s+казир\b"
        now_words = r"\bсейчас\b|\bказир\b|\bтез\b|\bсразу\b"
        if m := re.search(asap, t):
            tr.kind = "asap"
            cut(m)
        elif (pend or re.search(r"привез|достав|жеткиз", t)) and (m := re.search(now_words, t)):
            tr.kind = "asap"
            cut(m)
        elif m := re.search(r"\b(в|к)\s+обед\w*\b(?!\s+с\s)|\bв\s+полдень\b", t):
            self._set_clock(tr, 13 if "обед" in m[0] else 12, 0, "дня")
            cut(m)
        elif m := re.search(r"\bв\s+полночь\b", t):
            self._set_clock(tr, 24, 0, "ночи")
            cut(m)
        p.time = tr
        return t

    @staticmethod
    def _set_clock(tr: TimeRef, hour: int, minute: int, word: str) -> None:
        w = word or ""
        if re.match(r"дня|днем|вечер|тус|кеш", w):
            tr.explicit_part = True
            if hour < 12:
                hour += 12
        elif re.match(r"ноч|тун", w):
            tr.explicit_part = True
            if hour == 12:
                hour = 24
            elif 9 <= hour < 12:
                hour += 12
        elif re.match(r"утр|тан", w):
            tr.explicit_part = True
        elif hour >= 13 or hour == 0:
            tr.explicit_part = True
        tr.kind, tr.hour, tr.minute = "clock", hour, minute

    # ---------- люди и бюджет ----------
    COLLECTIVE = {
        "двоих": 2, "двое": 2, "вдвоем": 2, "троих": 3, "трое": 3, "втроем": 3, "четверых": 4, "четверо": 4, "вчетвером": 4,
        "пятерых": 5, "пятеро": 5, "впятером": 5, "шестерых": 6, "шестеро": 6, "вшестером": 6, "семерых": 7, "семеро": 7, "всемером": 7,
        "восьмерых": 8, "восьмеро": 8, "девятерых": 9, "десятерых": 10, "десятеро": 10, "екеумиз": 2, "ушеумиз": 3, "тортеумиз": 4,
        "бесеумиз": 5, "алтаумыз": 6, "жетеумиз": 7, "екеумизге": 2, "ушеумизге": 3, "тортеумизге": 4, "бесеумизге": 5, "екеуге": 2,
    }

    def _counts_dishes(self, rest: str) -> bool:
        """После числа стоят «порций» или блюдо во множественном числе: «пловов», «донеров», «лепёшек»."""
        m = re.match(r"\s*([а-я]{3,})", rest)
        return bool(m and (re.match(r"порци|штук", m[1]) or re.search(r"(?:ов|ев|ей|ек|ок)$", m[1]) and m[1] not in self.catalog.vocab and self.catalog.knows(m[1])))

    def _people_budget(self, t: str, original: str, p: Parsed, ctx: Context) -> str:
        cur = r"(?:тг|тенге\w*|теньге|₸|kzt|т\b)"
        t = re.sub(r"(\d+)\s*(?:млн|миллион\w*)", lambda m: str(int(m[1]) * 1_000_000), t)
        per = re.search(r"(на|с|за)\s+(человека|каждого|персону|чела|гостя|лицо)\b|с\s+носа|каждому|адам\s+басына|ар\s+адамга|на\s+одного\s+человека", original)

        def cut(m: re.Match) -> None:
            nonlocal t
            t = t[: m.start()] + " " + t[m.end():]

        who = r"(?:человек\w*|чел\b|персон\w*|гост\w*|людей|сотрудник\w*|взросл\w*|адам\w*|киси\w*|конак\w*|студент\w*|коллег\w*)"
        if (m := re.search(rf"(?:\b(?:на|для|нас)\s+)?(\d{{4,}})\s*{who}", t)) and not per:
            p.people = int(m[1])  # «5000 человек»: это гости, а не бюджет
            cut(m)

        # бюджет
        budget_patterns = [
            rf"(?:бюджет\w*|сумм\w*|лимит\w*)\s*(?:до|около|примерно|где\s+то|в|на|-|:|=|это|будет|у\s+нас|теперь|уже)*\s*(\d{{2,9}})\s*{cur}?",
            rf"(?:до|не\s+дороже|не\s+больше|не\s+более|в\s+пределах|максимум|уложиться\s+в|за|на|по|около|примерно)\s+(\d{{2,9}})\s*{cur}",
            rf"(\d{{2,9}})\s*{cur}?\s*(?:-?\s*(?:га|ге|ка|ке))?\s*(?:дейин|шейин|бюджет\w*)",
            r"(?:до|не\s+дороже|не\s+больше|не\s+более|в\s+пределах|максимум|уложиться\s+в)\s+(\d{3,9})\b",
            rf"\b(\d{{3,9}})\s*{cur}",
            r"(?:за|на|по)\s+(\d{4,9})\b",
            r"\b(\d{4,8})\b",
        ]
        if not re.search(r"\b(кв|дом|ул)\b", t):
            for pattern in budget_patterns:
                if m := re.search(pattern, t):
                    value = int(m[1])
                    if value < 100 and not re.search(cur, m[0]):
                        continue
                    if not re.search(rf"[а-яa-z₸]", m[0]) and self._counts_dishes(t[m.end():]):
                        continue  # «1000 пловов»: это количество, а не бюджет
                    p.budget = value
                    p.budget_per_person = bool(per)
                    cut(m)
                    break
        if per:
            t = re.sub(r"(на|с|за)\s+(человека|каждого|персону|чела|гостя|лицо)\b|каждому|адам\s+басына|ар\s+адамга", " ", t)

        # люди
        kids = re.search(r"(\d+)\s*(?:дет\w*|ребен\w*|ребят\w*|бала\w*)", t)
        if m := re.search(rf"(\d+)\s*(?:-|до|или)\s*(\d+)\s*{who}", t):
            p.people = max(int(m[1]), int(m[2]))
            cut(m)
        elif p.people:
            pass
        elif m := re.search(rf"(?:\b(?:на|для|нас|мы|бизбиз|биз|всего|уже|теперь)\s+)*(\d+)\s*-?\s*(?:х|ти|и)?\s*{who}", t):
            p.people = int(m[1])
            cut(m)
        elif m := re.search(r"\bнас\s+(?:будет\s+|уже\s+|теперь\s+|всего\s+|стало\s+)*(\d+)\b", t):
            p.people = int(m[1])
            cut(m)
        else:
            for w in words(original):
                if w in self.COLLECTIVE:
                    p.people = self.COLLECTIVE[w]
                    t = re.sub(rf"\b(?:на|для|мы|нас|биз)?\s*{p.people}\b", " ", t, count=1)
                    break
            else:
                if m := re.search(r"\b(?:на|для)\s+(\d{1,3})(?:\s*-?\s*х)?\b(?!\s*(?:порц|шт|дана|ресторан|\d|:))", t):
                    p.people = int(m[1])
                    cut(m)
                elif re.search(r"\b(для\s+себя|только\s+(мне|я|для\s+меня)|мне\s+одно(му|й)|я\s+один|я\s+одна|озиме|жалгыз\w*|оз\s+озиме)\b", original):
                    p.people = 1
                    t = re.sub(r"\b(для\s+себя|только\s+(мне|я|для\s+меня)|я\s+1|мне\s+1|озиме|жалгыз\w*|оз\s+озиме)\b", " ", t)
                elif ctx.pending == "people" and (m := re.search(r"\b(\d{1,4})\b", t)):
                    p.people = int(m[1])
                    cut(m)
        if kids and p.people:
            p.people += int(kids[1])
            t = re.sub(r"(\d+)\s*(?:дет\w*|ребен\w*|ребят\w*|бала\w*)", " ", t)
        # в ответ на вопрос о людях число не может быть бюджетом
        if ctx.pending == "people" and not p.people and 0 < p.budget <= 300 and "budget" not in t:
            p.people, p.budget = p.budget, 0
        return t

    # ---------- доставка, адрес, оплата ----------
    ZONE_SUBURB = r"за\s*город\w*|пригород\w*|кала\w*\s+сырт\w*|кала\w*\s+тыс\w*|нур\s*-?\s*сити\w*|келешек\w*|заречн\w*|\bпоселок\w*|\bпоселк\w*|\bауыл\w*|\bсело\b"
    ZONE_CITY = r"\b(в|по)\s+город\w*|\bв\s+черте\s+города|\bгород\w*\b|\bкалада\b|\bкала\s+иши\w*|\bкаланын\s+иши\w*|\bкала\b"
    STREET = r"\b(ул|улиц\w*|пр|просп\w*|пр-т|мкр\w*|микрорайон\w*|переул\w*|бульвар\w*|жк|кошеси\w*|дангыл\w*|шагын\s+аудан\w*|дом|квартир\w*|кв|подъезд\w*|абилкайыр\w*|абулхаир\w*)\b"

    def _checkout_words(self, t: str, raw: str, p: Parsed, ctx: Context) -> str:
        def has(pattern: str) -> bool:
            nonlocal t
            if re.search(pattern, t):
                t = re.sub(pattern, " ", t)
                return True
            return False

        if p.topic == "address" and p.has("question"):
            return t
        # адрес берём из исходного текста, чтобы сохранить написание
        chunks = [c.strip() for c in re.split(r"[,;\n]", raw) if c.strip()]
        addr = []
        about_delivery = bool(re.search(r"доставк|достав\w|город|привез|жеткиз|калад|кала ", fold(raw))) or ctx.pending in ("fulfilment", "zone", "time", "time_suggest", "upsell")
        about_delivery = about_delivery or bool(re.search(r"\b(кв|квартира|офис|подъезд|пэтер)\.?\s*\d", fold(raw)))  # «Абая 10, кв 5»
        for c in chunks:
            fc = fold(c)
            bare = about_delivery and re.fullmatch(r"\s*(?:(?:привез|достав|жеткиз)\w*\s+)?(я\s+|мы\s+|живу\s+)?(на\s+|по\s+)?[а-я]{4,}(\s+[а-я]{3,}){0,2}\s+\d{1,3}\s?[а-д]?(\s*(кв|/|-)\.?\s*\d+)?\s*", fc) \
                and not any(len(w) > 3 and self.catalog.knows(w) for w in words(c)) and not re.search(r"адам|человек|персон|порци|минут|час|сагат|тенге|вечер|утр|ноч|\bдня|днем|завтра|сегодня|кеш|танерт|ертен|бугин|после|около|примерно|бюджет", fc)
            named = re.search(r"\bадрес\w*\b.*\d|мекенжай\w*.*\d", fc)
            if (re.search(self.STREET, fc) and re.search(r"\d", fc)) or bare or named or addr and re.fullmatch(r"(кв|дом|д|подъезд|этаж|офис|корпус)?\.?\s*\d+\w?", fc):
                clean = re.sub(r"(?i)^(.*?\b(адрес|мекенжай\w*|доставка|доставку|доставьте|привезите|на адрес|жеткіз\w*)\b\s*(другой|новый|такой|теперь|жаңа)?\s*(на|по|в)?\s*[:\-–]?\s*)", "", c)
                clean = re.sub(r"(?i)^(я|мы|живу)\s+(на|по|в)?\s*", "", clean)
                clean = re.split(r"(?i)\s+(?:к|в)\s+\d{1,2}[:.]\d{2}|\s+(?:наличн|картой|каспи|kaspi)", clean)[0]
                addr.append(clean.strip(" .:-"))
                for piece in re.findall(r"\w+", fold(replace_number_words(c))):
                    t = re.sub(rf"\b{re.escape(piece)}\b", " ", t, count=1)
        if addr:
            spot = re.search(r"(нур\s*-?\s*сити|келешек|заречн\w*)(\s*-\s*\d+)?", fold(raw))
            place = raw[spot.start(): spot.end()] if spot and len(fold(raw)) == len(raw) else ""
            place = "" if any(place in a for a in addr) else place
            p.address = ", ".join(a for a in [place, *addr] if a)
        elif m := re.search(r"(?i)\b(?:адрес|мекенжай\w*)\s*[:\-–]?\s*(.{5,})", raw):
            if re.search(r"\d", m[1]) and not p.topic:
                p.address = m[1].strip()
                t = t[: t.find(fold(m[0])[:6])] if fold(m[0])[:6] in t else t

        if p.topic not in ("delivery", "min_time"):
            if has(r"\bсамовывоз\w*|\b(сам|сами|сама)\s+(за)?бер\w+|\bзабер\w+(\s+сам\w*)?|\bзабрать(\s+сам\w*)?|\bзаед\w+|\bподъед\w+|\bприед\w+|\bподойд\w+|\bзайд\w+|\bс\s+собой|\bнавынос|\bозим\s+ал\w*|\bозимиз\s+ал\w*|\bалып\s+кет\w*|\bкелип\s+ал\w*|\bоз\w*\s+алып\w*"):
                p.fulfilment = "pickup"
            elif has(r"\bдоставк\w*|\bдостав\w+|\bпривез\w+|\bжеткиз\w*|\bкурьер\w*|\bна\s+дом\b"):
                p.fulfilment = "delivery"
        if has(self.ZONE_SUBURB):
            p.zone = "suburb"
        elif has(self.ZONE_CITY):
            p.zone = "city"
        if p.topic != "payment":
            if has(r"\b(каспи(мен|ден|ге)?|kaspi|qr|кюар|перевод\w*)\b(\s*-?\s*(мен|пен|ден|qr|голд|gold))?"):
                p.payment = "kaspi"
            elif has(r"\bналичн\w*|\bналичк\w*|\bнал\b|\bналом\b|\bколма\s*-?\s*кол\w*|\bкэш\w*|\bcash\b|\bакшалай\b"):
                p.payment = "cash"
            elif has(r"\bкарт(ой|а|у|ою|очкой|амен|мен|ы)\b|\bбезнал\w*|\bтерминал\w*|\bvisa\b"):
                p.payment = "card"
        t = re.sub(r"\bопла\w+|\bтоле\w+", " ", t)
        return t

    def _looks_like_address(self, raw: str, t: str) -> bool:
        if "?" in raw or len(raw) < 4:
            return False
        if any(re.search(pat, t) for _, pat in TOPIC_PATTERNS):
            return False
        if re.search(r"\b(отмен\w*|самовывоз\w*|заберу|оператор\w*|добав\w*|убер\w*|замен\w*|дешевле|корзин\w*|озим\s+ал\w*|бас\s+тарт\w*|кос\w*)\b", t):
            return False
        toks = norm(raw).split()
        if len(toks) <= 2 and all(w in ACCEPT_WORDS or w in {"нет", "жок"} for w in toks):
            return False
        return bool(re.search(r"[a-zа-я]", t))

    def _address_answer(self, raw: str, t: str, p: Parsed, ctx: Context) -> Parsed:
        """Клиента спросили адрес: всё сообщение и есть адрес, кроме времени и оплаты, если они там названы."""
        keep = []
        for chunk in [c.strip() for c in re.split(r"[;,\n]", raw) if c.strip()]:
            fc = f" {fold(replace_number_words(chunk))} "
            probe = Parsed()
            rest = self._time(fc, probe, ctx)
            pay = Parsed()
            rest2 = self._checkout_words(rest, "", pay, ctx)
            pure = not norm(re.sub(r"\b(к|в|на|и|мен|пен)\b", " ", rest2)).strip()
            if probe.time.kind and pure:
                p.time = probe.time
                p.payment = p.payment or pay.payment
            elif pay.payment and pure:
                p.payment = pay.payment
            elif pay.zone and pure and not re.search(r"сити|келешек|заречн", fc):
                p.zone = pay.zone
            else:
                if re.search(r"нур\s*-?\s*сити|келешек|заречн|пригород", fc):
                    p.zone = "suburb"
                keep.append(chunk)
        p.address = re.sub(r"(?i)^(мой\s+)?(адрес|мекенжай\w*)\s*[:\-–]?\s*", "", ", ".join(keep))
        p.sure = True
        return p.clean()

    # ---------- да / нет / номера ----------
    def _yes_no(self, plain: str, p: Parsed, ctx: Context) -> None:
        toks = [w for w in plain.split() if w not in STATUS_FREE]
        if not toks:
            return
        s = plain.strip()
        if ctx.pending == "confirm" and s in ("все", "это все", "больше ничего", "достаточно", "хватит", "болды", "осы", "бари осы"):
            return  # «это всё» не отказ от заказа: переспросим подтверждение
        if REJECT_RE.match(s) and not p.has("clear"):
            if not (s.startswith(("все верно", "все правильно", "все подходит", "все хорошо", "все ок"))):
                p.add("reject")
                return
        if ctx.pending in ("upsell", "budget_over", "proposal") and re.search(r"\b(не надо|не нужно|керек емес|кереги жок|не хочу)\b", s):
            p.add("reject")
            return
        head = toks[0]
        if head in ACCEPT_CORE and not re.match(r"(можно|добавь|добавьте|давай|давайте|беру|возьму|возьмем|берем|оформить|кос|косыныз|косшы|оставь\w*)$", head):
            p.add("accept")
        elif all(w in ACCEPT_WORDS for w in toks) and any(w in ACCEPT_CORE for w in toks):
            p.add("accept")
        if re.search(r"\b(подтвержда\w*|растайм\w*|все верно|все правильно|оформля\w*|заказыва(ю|ем))\b", s) and not p.dishes:
            p.add("confirm")
            p.add("accept")
        if "+" in plain or s in {"👍"}:
            p.add("accept")

    def _options(self, t: str, plain: str, p: Parsed, ctx: Context) -> None:
        if re.search(r"\b(вместо|замени\w*|поменяй\w*|убер\w*|орнына|алып таста\w*)\b", plain):
            return  # «вместо первого» — это про позицию набора, а не выбор варианта
        if not ctx.options_count or p.time.kind or p.people and ctx.pending == "people":
            return
        s = plain
        picked: list[int] = []
        if m := re.search(r"\b(?:перв\w+|алгашкы)\s+(\d)\b", s):
            picked = list(range(1, int(m[1]) + 1))
        elif re.search(r"\b(оба|обе|екеуин?)\b", s):
            picked = [1, 2]
        for pattern, n in ORDINALS if not picked else []:
            if re.search(rf"\b({pattern})\b", s):
                picked.append(n)
        if picked and len([w for w in s.split() if len(w) > 3 and w not in ACCEPT_WORDS]) >= len(picked) + 2:
            picked = []  # «первый раз у вас, что лучше взять» — не выбор из списка
        cleaned = re.sub(r"\b(номер\w*|вариант\w*|пункт\w*|n|под|давай\w*|беру|возьму|возьмем|берем|хочу|пожалуйста|и|а|да|можно|мне|нам|ок|ши|шы|нуска|маган|алам\w*|й|е|ый|ое)\b", " ", s)
        rest = cleaned.split()
        if not picked and rest and all(w.isdigit() for w in rest):
            picked = [int(w) for w in rest]
        elif not picked and (m := re.search(r"\b(?:номер|вариант|пункт|n)\s+(\d{1,2})\b", s)):
            picked = [int(m[1])]
        picked = [n for n in picked if 1 <= n <= ctx.options_count]
        if picked:
            p.options = list(dict.fromkeys(picked))
            p.add("choose_option")
            if not re.search(r"[а-яa-z]{4,}", cleaned):
                p.people = 0

    # ---------- блюда ----------
    def _count_first(self, seg: str, exact: list) -> bool:
        """Число стоит перед блюдом и не входит в его название («4 сыра», «2 персоны»)."""
        m = re.search(r"\b(\d{1,6})\s+([а-я]{3,})", seg)
        if not m or self.catalog.query_tokens(seg[: m.start()]) or re.search(r"\b(на|для|за|номер|комбо|сет)\s*$", seg[: m.start()]):
            return False
        return not any((m[1], stem(m[2])) in zip(i.name_tokens, map(stem, i.name_tokens[1:])) for i, _ in exact)

    def _segment_dish(self, seg: str, p: Parsed, ctx: Context) -> tuple[Dish | None, bool]:
        """Возвращает (блюдо, найдено ли оно в меню)."""
        rest = ""
        for m in re.finditer(r"@(\d+)@", seg):
            rest = self._marks[int(m[1])]
        seg = re.sub(r"@\d+@", " ", seg)
        qty = 0
        exact = self.catalog.search(seg)
        digits = re.findall(r"\b\d+\b", seg)
        if self._count_first(seg, exact) or digits and not (exact and exact[0][1] >= 0.99 and digits[0] in exact[0][0].name_tokens):
            if m := re.search(r"(?:^|\s)(\d{1,6})\s*(?:x|х|шт\w*|порци\w*|дана|штук\w*)?\b", seg):
                qty = int(m[1])
                seg = seg[: m.start()] + " " + seg[m.end():]
            seg = re.sub(r"\b\d+\b", " ", seg)
        toks = self.catalog.query_tokens(seg)
        toks = [w for w in toks if self.catalog.knows(w) or not re.search(r"(ть|ться|ти|чь|етесь|итесь|аете|ляете)$", w)]  # глаголы не блюда
        toks = [w for w in toks if w not in ACCEPT_WORDS and w not in KZ_WORDS or self.catalog.knows(w) and len(w) > 3 or w in ROLE_WORDS]
        if not toks:
            return None, False
        query = " ".join(toks)
        found = self.catalog.search(query)
        return Dish(query=query, qty=qty, restaurant=rest), bool(found)

    def _dishes(self, t: str, plain: str, p: Parsed, ctx: Context) -> list[str]:
        """Находит блюда в том, что осталось от сообщения. Возвращает неразобранные куски."""
        leftover: list[str] = []
        t = t.replace("?", " , ").replace("!", " , ")
        if p.options and not re.search(r"[а-я]{4,}", re.sub(r"\b(номер|вариант|перв|втор|трет|четв|пят|шест|бирин|екинш|ушинш)\w*", "", t)):
            return leftover
        # замена и удаление
        if m := re.search(r"(?:замени\w*|поменяй\w*|смени\w*)\s+(.+?)\s+на\s+(.+)", t) or re.search(r"вместо\s+(\S+)\s+(?:дай\w*|давай\w*|хочу|возьм\w*|поставь\w*)?\s*(\S.+)", t) \
                or re.search(r"(.+?)\s*(?:ты|ти|ны|ни|ды|ди)?\s+орнына\s+(.+)", t):
            old, _ = self._segment_dish(m[1], p, ctx)
            new, _ = self._segment_dish(m[2], p, ctx)
            if not new and (m := re.search(r"(.+?)\s+вместо\s+(.+)", t)):  # «лагман вместо плова»
                old, new = self._segment_dish(m[2], p, ctx)[0], self._segment_dish(m[1], p, ctx)[0]
            if old and new:
                p.remove.append(old)
                p.dishes.append(new)
                p.add("replace_dish")
                return leftover
        removing = re.search(r"\b(убер\w*|убра\w*|удал\w*|исключ\w*|выкин\w*|алып\s+таста\w*|алып\s+тасы\w*)\b", t)
        if removing:
            body = t.replace(removing[0], " ")
            for seg in re.split(r"[,;]|\bи\b|\bжане\b", body):
                d, _ = self._segment_dish(seg, p, ctx)
                if d:
                    p.remove.append(d)
            if p.remove:
                p.add("remove_dish")
                return leftover
        known = [norm(k) for k in ctx.known_dishes]
        if m := re.search(r"\bбез\s+([а-я]+(?:\s+[а-я]+)?)", t):
            word = m[1].split()[0]
            stem_ = word[:4]
            if any(any(w.startswith(stem_) for w in k.split()) for k in known):
                p.remove.append(Dish(query=word))
                p.add("remove_dish")
            elif word not in {"меня", "нас"}:
                p.comment = "без " + re.sub(r"\s*\b(пожалуйста|плиз|пж|и|а|на|с|в)$", "", m[1])
            t = t[: m.start()] + " " + t[m.end():]
        if m := re.search(r"([^,;.]+?)\s+(не\s+(?:надо|нужн\w*|хочу|хотим|буду|будем|люблю|любим|ем|едим)|керек\s+емес|жемей\w*)\b", t) \
                or re.search(r"\bне\s+(?:надо|нужн\w*|хочу|хотим|буду|будем|люблю|любим|ем|едим)\s+([^,;.]+)", t):
            d, _ = self._segment_dish(m[1], p, ctx)
            t = t[: m.start()] + " " + t[m.end():]  # «пицца керек емес» — точно не заказ пиццы
            if d and any(any(w.startswith(d.query[:4]) for w in k.split()) for k in known):
                p.remove.append(d)
                p.add("remove_dish")
                return leftover
            if d and not re.search(r"[а-я]{4,}", t):  # «не хочу плов»: плова в заказе нет, значит просят подобрать другое
                p.avoid.append(d.query)
                p.add("other_option" if ctx.pending == "proposal" else "recommend")
                return leftover

        p.add_to = bool(ADD_VERB.search(t) or ADD_VERB.search(plain))
        verb = bool(ORDER_VERB.search(t)) or bool(ORDER_VERB.search(plain))
        about = p.topic in ASK_TOPICS
        seen_mark = False  # вопрос в сообщении уже встретился
        for chunk in re.split(r"[,;\n+]|(?<=\D)\.(?=\D)", t):
            if not chunk.strip():
                continue
            strong, marked = bool(STRONG_ORDER.search(chunk)), ASKED in chunk
            whole = re.sub(r"@\d+@", " ", chunk)
            hit = self.catalog.search(re.sub(r"^\s*\d+\s", " ", whole))
            parts = [chunk]
            if not (hit and hit[0][1] >= 0.95 and len(self.catalog.query_tokens(whole)) >= 2 and " и " in whole):
                parts = re.split(r"\s(?:и|жане|тагы|еще|плюс|а также|потом|мен|бен|пен)\s(?!\s*с\s)", chunk)
            tail = next((s.split(ASKED, 1)[1] for s in parts if ASKED in s), "")
            for seg in parts:
                if not about or ASKED not in t:
                    self._asking = about
                elif marked:  # «хочу плов и сколько стоит айран»: плов в заказ, айран в вопрос
                    self._asking = seen_mark or ASKED in seg or not (strong and re.search(r"[а-я]{3}", tail))
                else:  # блюда до вопроса заказаны, после вопроса только со словом «дайте»
                    self._asking = seen_mark and not strong
                seen_mark = seen_mark or ASKED in seg
                dish, ok = self._segment_dish(seg, p, ctx)
                if dish is None:
                    continue
                if ok:
                    self._add_dish(dish, p)
                    continue
                # цена/вопрос/жалоба не блюдо; незнакомое слово после «хочу» считаем несуществующим блюдом
                toks = dish.query.split()
                known_part = [w for w in toks if self.catalog.knows(w)]
                if known_part and len(toks) <= 5:
                    self._add_dish(dish, p)
                elif (dish.qty and len(toks) == 1 and ctx.pending != "address" or NOT_SOLD.search(" ".join(toks))) and not p.comment:  # «два пива»: скажем, что этого нет
                    self._add_dish(dish, p)
                elif verb and len(toks) <= 3 and not p.has("greeting", "thanks") and not (p.people or p.budget or p.cuisines or p.comment):
                    self._add_dish(dish, p)
                    leftover.append(dish.query)
                else:
                    leftover.append(dish.query)
        if about and ASKED in t and p.dishes and not p.topic_dish:
            general = p.topic == "halal" and re.search(r"\b(у\s+вас|сизде\w*|все)\b", t)
            if STRONG_ORDER.search(t):  # «хочу плов, он острый?»: и отвечаем, и добавляем
                p.topic_dish = p.dishes[-1].query
            elif not general:  # «плов чайханский, сколько стоит?»: это только вопрос
                p.topic_dish, p.dishes = p.dishes[0].query, []
                p.intents.remove("order_dish")
        return leftover

    def _add_dish(self, dish: Dish, p: Parsed) -> None:
        toks = dish.query.split()
        if self._asking:
            p.topic_dish = p.topic_dish or dish.query
            if dish.restaurant and dish.restaurant not in p.restaurants:
                p.restaurants.append(dish.restaurant)
            return
        if len(toks) == 1 and toks[0] in PROTEIN_WORDS and not dish.qty:
            p.want.append(PROTEIN_WORDS[toks[0]])
            return
        role = ROLE_WORDS.get(toks[0]) if len(toks) == 1 else None
        if role in ("breakfast", "soup", "dessert") and not dish.qty and (p.people or p.budget or role == "breakfast"):
            p.want.append(role)
            return
        p.dishes.append(dish)
        p.add("order_dish")

    # ---------- итог ----------
    def _finish(self, plain: str, leftover: list[str], p: Parsed, ctx: Context) -> None:
        if (p.people or p.budget or p.cuisines or p.exclude or [w for w in p.want if w != "no_preference"]) and not p.has(
            "order_dish", "question", "remove_dish", "replace_dish"
        ):
            p.add("recommend")
        if p.has("recommend") and p.has("order_dish") and not (p.cuisines or p.budget):
            p.intents.remove("recommend")
        if p.address and p.has("other_option"):
            p.intents.remove("other_option")
        if ctx.pending in ("proposal", "low_budget") and not p.dishes and (p.fulfilment or p.zone or p.time.kind or p.payment or p.address) and \
                re.match(r"\s*(ну\s+|да\s+|ок\s+)?(беру|берем|возьму|возьмем|аламын|аламыз|оформляй\w*)\b", plain):
            p.add("accept")  # «беру, доставка в городе»
        if p.avoid and all(set(a.split()) <= {"ничего", "больше", "никакого", "этого"} for a in p.avoid):  # «ничего не надо»: отказ, а не название блюда
            p.avoid = []
            p.intents = [i for i in p.intents if i != "recommend"]
            p.add("reject")
        if p.has("other_option", "cheaper") and p.has("reject"):
            p.intents.remove("reject")
        p.only = bool(p.dishes and not p.add_to and not p.remove and ONLY.search(plain))
        refused_upsell = ctx.pending == "upsell" and p.has("order_dish") and not p.add_to  # «нет, только плов»
        if p.has("reject") and not refused_upsell and (p.has("order_dish", "remove_dish", "replace_dish") or p.exclude):
            p.intents.remove("reject")
        if re.search(r"\bбот\b|погод\w*|анекдот\w*|стих\w*|президент\w*|курс\s+доллар\w*|реши\s", plain) and not p.has("question", "order_dish"):
            p.add("offtopic")
        n = len(plain.split())
        meaningful = bool(p.intents or p.people or p.budget or p.time.kind or p.fulfilment or p.zone or p.payment or p.address)
        short = n <= 4 and bool(ctx.pending)
        p.sure = meaningful and not leftover and not p.comment and all(self.catalog.search(d.query) for d in p.dishes) and (short or p.has("clear", "operator", "choose_option") and n <= 6)
