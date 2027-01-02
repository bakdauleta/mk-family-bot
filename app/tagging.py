"""Теги для подбора. Считаются из названия, категории, состава и веса.

Важное различие по источнику:
- base: так написано в исходной базе (например, spicy = «да»);
- name / composition: прямо видно из названия или состава;
- description: написано в описании блюда с сайта (бывают ошибки, поэтому расхождение с названием отмечаем тегом unclear);
- part: у комбо так помечено блюдо, которое в него входит;
- category: следует из раздела меню;
- weight: оценка по весу порции;
- recipe: так блюдо обычно готовят. Такой тег используется ТОЛЬКО для осторожного исключения
  («без острого», «без молочного»). Бот никогда не выдаёт его клиенту за факт.
"""
from __future__ import annotations

import re

from .text import norm, replace_number_words, stem

PROTEIN = {
    "chicken": r"\bкур(?!дюк|аг|кум|орт)|чикен|цыпл|товук|тавук|наггетс",
    "beef": r"говя|телят|\bбиф|бифштекс|бефстроган|ростбиф",
    "lamb": r"баран|ягнен|ягнят",
    "horse": r"конин|\bказы\b|\bтай (кабырга|куырдак)",
    "fish": r"лосос|семг|рыб|сазан|балык|судак|осетр|\bуха\b|фиш энд|фишбург|филадельф",
    "seafood": r"кревет|краб|морепр",
}
# Поле main_protein_auto заполнено автоматически. Берём его, только если название его подтверждает.
BASE_PROTEIN = {"курица": "chicken", "говядина": "beef", "баранина": "lamb", "конина": "horse", "рыба": "fish",
                "морепродукты": "seafood"}

SPICY_NAME = r"\bостр|спайси|\bчили|кимчи|аччик|халапен"
SPICY_RECIPE = r"том ям|токпокки|яннем|карри|вулкан|\bлава|пеп+ерон|адана|аджик|суджук|васаби"
DAIRY_NAME = (r"сыр|сливоч|молок|молоч|моцар|страчат|\bчиз|сметан|айран|кумыс|кымыз|шубат|крим|крем|пармез|фета|курт\b|"
              r"балкаймак|иримшик|йогурт|творо[гж]|брынз|кефир|чеддер|\bгауд|маскарпон|рикот|каймак|сулугун|морож")
DAIRY_RECIPE = (r"пицц|хачапур|альфредо|карбонар|лазан|латте|капучино|\bраф\b|милкшейк|коктейль|чизкейк|торт|пирожн|"
                r"филадельф|цезар|греческ|панкейк|вафл|блин|\bкаша|круассан|омлет|пудинг|рулет$|менемен|мыхлама|"
                r"чилбыр|пюре|болоньез|фетучин|равиол|паста|фрикасе|гратен|искандер|али назик|манты|шоколад|"
                r"сырник|макарун|малага|ягодный рай|бургер|завтрак|морож|смузи|сутли|бенедикт|бейти|кесадиль|"
                r"борщ|пельмен|бефстроган|клаб|мохито шейк|десерт")
NUTS_NAME = r"арахис|орех|фисташ|миндал|кешью|фундук|пекан|марципан"
NUTS_RECIPE = r"пахлав|дубайск|макарун|сникерс|жент|гранол|халв|шобиет|ангел|angel|\bпесто|нутелл|пралин|грильяж"
EGG_RECIPE = r"омлет|яичн|яйц|глазунь|скрэмбл|сырник|блин|панкейк|вафл|менемен|шакшук|пашот|бенедикт|торт|пирожн|чизкейк|круассан"
GLUTEN_RECIPE = (r"хлеб|лепеш|\bнан\b|багет|чиабат|тост|гренк|пицц|пиде|паст|лагман|лапш|сомян|манты|самса|чебурек|"
                 r"бургер|сэндвич|круассан|дурум|донер|ролл\b|шницел|наггетс|рамен|удон|блин|вафл|панкейк|сырник|"
                 r"торт|пирожн|чизкейк|пахлав|борек|симит|хачапур|кутаб|чуду|бешбармак|кеспе|чучвар|тушпар|пельмен|"
                 r"лаваш|булоч|булк|тортиль|сухар|печень|булгур|\bтест[оаеу]|тестом|пшени|штрудел|бисквит|"
                 r"баурсак|баурсак|бауырсак|фетучин|лазан|равиол|спагет|кесадиль|борщ|стрипс|панировк|нарын|угра")
PORK_RISK = r"колбас|пеп+ерон|бекон|ветчин|франкфурт|баварск|сосис|суджук"
MEAT_RISK = (r"мяс|кебаб|шашлык|бургер|донер|дурум|кофте|кефте|котлет|тефтел|митбол|люля|фарш|стейк|\bет\b|кабырга|куырдак|"
             r"бешбармак|плов|пилав|лагман|долма|манты|самса|чебурек|шурпа|шорпа|сорпа|кеспе|нарын|мастава|мошава|"
             r"чучвар|тушпар|борщ|рамен|болоньез|пельмен|гуляш|каурма|казан|мангал|антрекот|вырезк|медальон|рулет кебаб|"
             r"изгара|гювеч|искандер|якитори|шницел|стрипс|бифштекс|англ|америк|баварск|деревенск")
# В описаниях слово «плов» или «шашлык» часто просто для красоты («спутник шашлыка»), поэтому здесь только прямые признаки мяса.
MEAT_DESC = r"(?<!к )мясн|(?<!к )\bмяс[оа]|фарш|котлет|тефтел|кефте|колбас|бекон|ветчин|суджук|пеп+ерон"
VEG_NAME = r"овощ|гриб|шампин|тыкв|маргарит|\bсыр|\bрис\b|картоф|булгур|чечевиц|баклаж|свекл|хумус|авокадо|греческ|ачичук|" \
           r"зелень|зелен|каша|брокколи|томат|сырник|блины с ягод|вафл|панкейк|круассан с (ягод|шокол|миндал|сыр)|гранол|асаи"

ASIAN = r"рамен|том ям|токпокки|кимчи|удон|\bwok\b|\bвок\b|воккер|поке|якитори|терияки|фунчоз|унаги|unagi|онигири|ролл\b|\bроллы?\b|" \
        r"жаренн?ый рис|свит чили|тибян|май таи|май тай"
KAZAKH = r"бешбармак|куырдак|кеспе|баурсак|бауырсак|казы|кымыз|кумыс|шубат|сорпа|кабырга|казахск|жент"
UZBEK = r"плов|лагман|манты|самса|шурпа|шорпа|мастава|мошава|нарын|чучвар|долма|казан кебаб|ачичук|ташкент|узбек|афсона|" \
        r"наманган|люля|шашлык|дапанджи|гуштли|товук|угра"
TURKISH = r"донер|дурум|пиде|кофте|кефте|чобан|адана|чопшиш|искандер|менемен|турецк|пилав|пахлав|симит|борек|инчик|исвеч|" \
          r"гювеч|бейти|али назик|тавук|чилбыр|стамбул"
FASTFOOD = r"бургер|пицц|донер|дурум|наггетс|фри\b|сэндвич|шницель с фри|хот ?дог|стрипс|кебаб с фри|fast food|фаст фуд|ролл цезар"
EUROPEAN = r"паст|фетучин|лазан|равиол|спагет|стейк|шницел|бефстроган|фрикасе|пиццет|цезар|круассан|бифштекс|суп пюре|" \
           r"крем суп|рототол|ротоло|омлет|сэндвич|греческ"

DRINK_CAT = r"напитк|лимонад|авторский чай"
DRINK_NAME = r"^латте|^лимонад|^айс ти|^чай\b|^капучино|^американо|^раф\b"
BREAD_NAME = r"^(узбекская )?лепешка|^нан дастархан|^таба нан|^хлебн|^хлеб |^симит|ата нан$|^баурсаки$|^багет|^чиабатт|^тост американ|^гренки к супу"
SIDE_NAME = r"^рис$|^рис паровой|^рис с овощами|^картофель фри|^картофельн|^булгур|^овощи"


# Чего ещё избегают гости: (прямо названо в меню, обычно есть по рецепту)
MORE_LIMITS = {
    "mushroom": (r"гриб|шампин|вешен", r"том ям|фрикасе|жульен"),
    "honey": (r"\bмед(?!ал|н|л)", r"пахлав|гранол|чак чак|\bжент"),
    "sesame": (r"кунжут|тахин", r"симит|хумус|бургер|халв|унаги|\bролл\b|воккер|\bwok\b|поке|том ям"),
    "soy": (r"\bсоев|\bсо[яию]\b|тофу", r"терияки|удон|рамен|воккер|\bwok\b|унаги|поке|токпокки|том ям|лагман|жаренн?ый рис|фунчоз"),
    "sugar": (r"сахар|сироп|\bмед(?!ал|н|л)|карамел|шоколад|сгущ|варень",
              r"кола|фанта|спрайт|фьюз|айс ти|лимонад|компот|морс|\bсок|милкшейк|смузи|мохито|коктейл|\bкрим\b|круассан|вафл|панкейк|блин|"
              r"сырник|каша|терияки|унаги|свит чили|барбекю|торт|десерт|морож|\bпай\b|пико|пепси|\bраф\b"),
}


# Слова, по которым видно, что продукт прямо назван в меню. По ним бот отвечает на «там есть орехи?» и показывает само слово.
NAMED = {
    **PROTEIN, "dairy": DAIRY_NAME, "nuts": NUTS_NAME,
    "egg": r"яйц|яиц|яичн|омлет|глазунь|пашот|скр[эе]мбл",
    "gluten": r"глютен|пшени|\bмук[аеиоу]|лапш|хлеб|лепеш|лаваш|булоч|булк|\bтест[оаеу]|сухар|гренк|панировк|\bпаст[аыуе]\b|багет|круассан|тортиль|бисквит",
    "pork": r"свинин|свиной|бекон",
    "meat": "|".join(PROTEIN[p] for p in ("chicken", "beef", "lamb", "horse")) + r"|(?<!к )мясн|\bмяс[оа]|фарш|колбас|суджук|пеп+ерон",
    **{key: named for key, (named, _) in MORE_LIMITS.items()},
}
# Продукты не из списка выше («аллергия на киви») ищем в меню по самому слову. Ключ такого ограничения: "=киви".
SAME_FOOD = {"помидоры": r"помидор|томат|\bчерри", "картофель": r"картоф|картош|\bфри\b", "цитрусовые": r"цитрус|лимон|лайм|апельсин|мандарин|грейпфрут",
             "перец": r"\bпер(ец|ц)", "огурцы": r"огур", "зелень": r"зелень|зелени|зеленью|кинз|укроп|петруш", "шоколад": r"шокол|какао|брауни",
             "алкоголь": r"алкогол|\bвин(о|а|ом)\b|коньяк|\bром\b"}

# Слова, за которыми продукт может скрываться: в «ягодном» десерте бывает клубника
RELATED = {"клубника": r"\bягод", "лимон": r"цитрус", "кинза": r"зелень|зелени|зеленью", "укроп": r"зелень|зелени|зеленью", "петрушка": r"зелень|зелени|зеленью"}


def own_words(text: str) -> str:
    """Убирает из описания то, с чем блюдо советуют есть: «гарнир к мясу и рыбе» не значит, что внутри рыба."""
    food = r"(?:мяс|рыб|птиц|шашлык|плов|кебаб)\w*"
    return re.sub(rf"(?i)\bк\s+{food}(?:(?:,|\s+и|\s+или)\s*{food})*", " ", text)


def _named(key: str, word: str) -> bool:
    if not key.startswith("="):
        return _has(NAMED[key], word)
    if pattern := SAME_FOOD.get(key[1:]):
        return _has(pattern, word)
    root = stem(norm(key[1:]))
    return stem(word) == root or len(root) >= 4 and word.startswith(root)


def mentions(key: str, *texts: str | None) -> list[str]:
    """Слова из названия, состава или описания, в которых прямо назван продукт: ["фисташковой", "грецкий орех"]."""
    found: dict[str, None] = {}
    for word in re.findall(r"[^\W\d_]+(?:-[^\W\d_]+)*", own_words(" ".join(t for t in texts if t))):
        if _named(key, norm(word)):
            found.setdefault(word.lower())
    return list(found)[:4]


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text) is not None


def role_of(category: str, name: str) -> str:
    c, n = norm(category), norm(name)
    if c == "комбо":
        return "combo"
    if _has(DRINK_CAT, c) or _has(DRINK_NAME, n):
        return "drink"
    if c == "соусы":
        return "sauce"
    if _has(BREAD_NAME, n) or c == "хлеб":
        return "bread"
    if _has(r"десерт|пахлав|сладости|снеки", c):
        return "dessert"
    if c.startswith("салат") or n.startswith("салат"):
        return "salad"
    if c == "супы" or c == "суп":
        return "soup"
    if _has(r"детск", c):
        return "kids"
    if _has(r"^наггетс|^стрипс|^сырные палочки|^онигири", n):
        return "snack"
    if _has(r"гарнир", c) or _has(SIDE_NAME, n):
        return "side"
    if _has(r"завтрак|брекфест", c) or _has(r"завтрак|менемен|круассан|вафли", n) and c == "спешл меню":
        return "breakfast"
    if _has(r"закуск", c):
        return "snack" if not _has(r"бургер|сэндвич|клаб|кесадиль|ролл", n) else "main"
    if _has(r"выпечк", c):
        return "pastry"
    return "main"


def serves_of(role: str, name: str, composition: str | None, weight: float | None, category: str) -> tuple[int, str]:
    """На сколько человек рассчитана позиция и откуда это известно."""
    n = norm(replace_number_words(name))
    if m := re.search(r"на (\d+)(?: (\d+))?(?:х| х)?\b", n):
        return int(m.group(1)), "name"
    if m := re.search(r"(\d+) персон", n):
        return int(m.group(1)), "name"
    if m := re.search(r"от (\d+) человек", n):
        return int(m.group(1)), "name"
    if role == "combo" and composition:
        mult = [int(x) for x in re.findall(r"×\s*(\d+)", composition)]
        return (max(mult) if mult else 1), "composition"
    if role == "main" and weight and (weight >= 900 or norm(category) == "блюда на компанию"):
        return max(1, int(weight // 450)), "weight"
    return 1, "category"


def related(key: str, *texts: str | None) -> bool:
    """Продукт прямо не назван, но вполне может быть внутри."""
    return key in {f"={k}" for k in RELATED} and _has(RELATED[key[1:]], norm(" ".join(t for t in texts if t)))


def compute_tags(*, restaurant: str, category: str, name: str, composition: str | None, spicy: str | None,
                 protein: str | None, weight: float | None, spiciness: str | None = None,
                 spiciness_note: str | None = None, description: str | None = None, foreign: bool = False) -> dict[str, str]:
    """Возвращает {тег: источник}. foreign: описание скопировано от другого блюда."""
    tags: dict[str, str] = {}

    def add(tag: str, source: str) -> None:
        tags.setdefault(tag, source)

    n, comp, cat = norm(name), norm(composition or ""), norm(category)
    desc = norm(own_words(description or ""))
    full = f"{n} | {comp}"
    role = role_of(category, name)
    add(f"role:{role}", "category")
    serves, src = serves_of(role, name, composition, weight, category)
    add(f"serves:{serves}", src)

    mark = (spiciness or "").strip().lower()
    if (spicy or "").strip().lower() == "да" or mark == "острое":
        add("spicy", "base")
    if _has(SPICY_NAME, n):
        add("spicy", "name")
    elif _has(SPICY_NAME, comp):
        add("spicy", "composition")
    if "spicy" in tags:
        pass
    elif mark == "неострое":
        add("mild", "base")
        if "острым перцем" in (spiciness_note or ""):
            add("pepper_side", "base")  # само блюдо неострое, но рядом кладут острый перец
        elif "пикантн" in (spiciness_note or ""):
            add("piquant", "base")
    elif _has(SPICY_RECIPE, full):
        add("maybe_spicy", "recipe")

    if role != "drink":
        for tag, pattern in PROTEIN.items():
            if _has(pattern, n):
                add(tag, "name")
            elif comp and _has(pattern, comp):
                add(tag, "composition")
        named_meat = {t for t in PROTEIN if t in tags}
        in_desc = {t for t, pattern in PROTEIN.items() if desc and _has(pattern, desc)}
        if foreign or named_meat and in_desc and not named_meat & in_desc:
            add("unclear", "description")
        for tag in in_desc:
            add(tag, "description")

    if "seafood" in tags and "fish" not in tags and _has(r"краб", f"{full} | {desc}"):
        add("maybe_fish", "recipe")  # краб-крем и снежный краб обычно делают из рыбного сурими

    for tag, named, recipe in (("dairy", DAIRY_NAME, DAIRY_RECIPE), ("nuts", NUTS_NAME, NUTS_RECIPE),
                               *((k, named, recipe) for k, (named, recipe) in MORE_LIMITS.items())):
        if _has(named, n):
            add(tag, "name")
        elif comp and _has(named, comp):
            add(tag, "composition")
        elif desc and _has(named, desc):
            add(tag, "description")
        elif _has(recipe, full if role == "drink" else f"{full} | {desc}"):
            add(f"maybe_{tag}", "recipe")
    if role == "dessert" and "sugar" not in tags:
        add("maybe_sugar", "recipe")
    if _has(r"том ям", n):  # в пасту том ям обычно кладут креветки и рыбный соус
        for tag in ("fish", "seafood"):
            if tag not in tags:
                add(f"maybe_{tag}", "recipe")
    # Описания напитков полны чужих блюд («айран — лучший спутник плова»), поэтому там верим только названию.
    wide = full if role == "drink" else f"{full} | {desc}"
    if _has(EGG_RECIPE, wide):
        add("maybe_egg", "recipe")
    if _has(GLUTEN_RECIPE, wide):
        add("maybe_gluten", "recipe")
    if _has(PORK_RISK, wide):
        add("maybe_pork", "recipe")

    has_animal = any(t in tags for t in PROTEIN)
    if role in ("drink", "dessert", "bread", "sauce"):
        pass
    elif has_animal or _has(MEAT_RISK, full) or _has(MEAT_DESC, desc):
        add("maybe_meat", "recipe")
    elif _has(VEG_NAME, n):
        add("veg", "name")
    # Мясо есть, но какое — не написано («плов», «манты»). Тому, кто не ест говядину, такое сами не предлагаем.
    if "unclear" in tags:
        add("unknown_meat", "description")
    if role not in ("drink", "dessert", "bread", "sauce"):
        parts = [x for x in re.split(r"[,;+]", (composition or "").lower()) if x.strip()] if role == "combo" and composition else [name]
        if any(_has(MEAT_RISK, norm(x)) and not any(_has(pat, norm(x)) for pat in PROTEIN.values()) for x in parts) and \
                not (role != "combo" and has_animal):
            add("unknown_meat", "recipe")

    # кухня
    if restaurant == "Wok Point" and role in ("main", "soup", "combo", "snack") and not _has(FASTFOOD + r"|кебаб", n):
        add("c:asian", "category")
    if cat in ("роллы", "японская кухня"):
        add("c:asian", "category")
        add("c:japanese", "category")
    if cat == "азия" or _has(ASIAN, n):
        add("c:asian", "name")
    if restaurant == "Sarqyt":
        add("c:turkish" if cat == "турецкая кухня" else "c:kazakh", "category")
    elif _has(KAZAKH, n):
        add("c:kazakh", "name")
    if restaurant == "AFSONA" and cat in ("горячие блюда", "лагманы", "мангал", "супы", "блюда на компанию", "комбо"):
        add("c:uzbek", "category")
    elif restaurant != "Sarqyt" and _has(UZBEK, full):
        add("c:uzbek", "name")
    if restaurant == "Taksim Fast Food" and not _has(r"бургер|пицц", n):
        add("c:turkish", "category")
    elif _has(TURKISH, n):
        add("c:turkish", "name")
    if restaurant == "Friday" or _has(FASTFOOD, full):
        add("c:fastfood", "name")
    if restaurant in ("NAN Cakes&Bakes", "Traveler's Coffee") and (
        _has(EUROPEAN, full) or cat in ("горячие блюда", "паста", "пиццеты", "боулы")
        or cat == "основные блюда" and not _has(TURKISH, n)
    ):
        add("c:european", "name")
    elif _has(r"спагет|фетучин", n):
        add("c:european", "name")
    if cat in ("горячие напитки", "авторский чай") or _has(r"^латте|^чай\b", n):
        add("c:coffee", "category")
    if role in ("dessert", "pastry") or cat == "сладкие завтраки":
        add("c:bakery", "category")
    return tags
