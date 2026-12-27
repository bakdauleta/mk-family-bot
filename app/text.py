"""Нормализация текста: регистр, казахские буквы, латиница, основы слов, числа прописью."""
from __future__ import annotations

import re
from functools import lru_cache

import snowballstemmer

# Казахские буквы сводим к русским: так «керек адамға» и «керек адамга» дают один результат.
KZ_FOLD = str.maketrans(
    {"ә": "а", "ғ": "г", "қ": "к", "ң": "н", "ө": "о", "ұ": "у", "ү": "у", "һ": "х", "і": "и", "ё": "е"}
)
KZ_LETTERS = set("әғқңөұүһі")

# Латиница: сначала частые слова целиком, затем посимвольно.
LATIN_WORDS = {
    "pizza": "пицца", "cheeseburger": "чизбургер", "chickenburger": "чикенбургер", "burger": "бургер",
    "cola": "кола", "coca": "кока", "coffee": "кофе", "tea": "чай", "latte": "латте", "mix": "микс",
    "plov": "плов", "doner": "донер", "kebab": "кебаб", "salat": "салат", "wok": "вок", "sushi": "суши",
    "roll": "ролл", "ice": "айс", "hot": "хот", "fast": "фаст", "food": "фуд", "chicken": "чикен",
    "cheese": "чиз", "zhok": "жок", "joq": "жок", "iya": "ия", "ia": "иа", "ok": "ок", "okay": "ок",
    "kaspi": "каспи", "nan": "нан", "beshbarmak": "бешбармак", "lagman": "лагман", "manty": "манты",
}
_LAT_MULTI = [("shch", "щ"), ("sch", "щ"), ("sh", "ш"), ("ch", "ч"), ("zh", "ж"), ("kh", "х"), ("ts", "ц"),
              ("ya", "я"), ("yu", "ю"), ("yo", "е")]
_LAT_ONE = {
    "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х", "i": "и", "j": "ж", "k": "к",
    "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "q": "к", "r": "р", "s": "с", "t": "т", "u": "у", "v": "в",
    "w": "в", "x": "кс", "y": "ы", "z": "з",
}

_word_re = re.compile(r"[a-zа-я0-9]+")
_stemmer = snowballstemmer.stemmer("russian")

# Казахские окончания, которые клиент цепляет к названию блюда: «пловты», «донерлер», «самсаны».
_KZ_SUFFIX = re.compile(r"(лардын|лерди|ларды|дарды|терди|тарды|лар|лер|дар|дер|тар|тер|нын|нин|дын|дин|тын|тин|"
                        r"мен|бен|пен|дан|ден|тан|тен|нан|нен|га|ге|ка|ке|ны|ни|ды|ди|ты|ти)$")


def fold(text: str) -> str:
    return text.lower().translate(KZ_FOLD)


def _latin(word: str) -> str:
    if not re.fullmatch(r"[a-z]+", word):
        return word
    if word in LATIN_WORDS:
        return LATIN_WORDS[word]
    for src, dst in _LAT_MULTI:
        word = word.replace(src, dst)
    return "".join(_LAT_ONE.get(ch, ch) for ch in word)


def words(text: str) -> list[str]:
    """Слова в нижнем регистре, без пунктуации, казахские буквы и латиница сведены к русским."""
    text = re.sub(r"\bс/г\b", "газ", re.sub(r"\bб/г\b", "негаз", fold(text)))  # вода «с/г» и «б/г»
    return [_latin(w) for w in _word_re.findall(text)]


def norm(text: str) -> str:
    return " ".join(words(text))


@lru_cache(maxsize=20000)
def stem(word: str) -> str:
    if word.isdigit() or len(word) <= 3:
        return word
    return _stemmer.stemWord(word)


@lru_cache(maxsize=20000)
def kz_stem(word: str) -> str:
    """Срезает одно казахское окончание, если после этого остаётся хотя бы три буквы."""
    cut = _KZ_SUFFIX.sub("", word)
    return cut if len(cut) >= 3 else word


# ---------- числа ----------
_RU_UNITS = {
    "ноль": 0, "один": 1, "одна": 1, "одно": 1, "одного": 1, "одну": 1, "одной": 1, "одному": 1,
    "два": 2, "две": 2, "двух": 2, "двое": 2, "двоих": 2, "двоем": 2, "вдвоем": 2, "двум": 2, "двоим": 2,
    "три": 3, "трех": 3, "трое": 3, "троих": 3, "втроем": 3, "троем": 3, "трем": 3, "троим": 3,
    "четыре": 4, "четырех": 4, "четверо": 4, "четверых": 4, "вчетвером": 4, "четвером": 4,
    "пять": 5, "пяти": 5, "пятеро": 5, "пятерых": 5, "впятером": 5, "пятером": 5,
    "шесть": 6, "шести": 6, "шестеро": 6, "шестерых": 6, "вшестером": 6,
    "семь": 7, "семи": 7, "семеро": 7, "семерых": 7, "всемером": 7,
    "восемь": 8, "восьми": 8, "восьмеро": 8, "восьмерых": 8,
    "девять": 9, "девяти": 9, "девятеро": 9, "девятерых": 9,
    "десять": 10, "десяти": 10, "десятеро": 10, "десятерых": 10,
    "одиннадцать": 11, "одиннадцати": 11, "двенадцать": 12, "двенадцати": 12, "тринадцать": 13,
    "четырнадцать": 14, "пятнадцать": 15, "пятнадцати": 15, "шестнадцать": 16, "семнадцать": 17,
    "восемнадцать": 18, "девятнадцать": 19,
}
_RU_TENS = {
    "двадцать": 20, "двадцати": 20, "тридцать": 30, "тридцати": 30, "сорок": 40, "пятьдесят": 50,
    "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80, "девяносто": 90, "сто": 100, "двести": 200,
    "триста": 300, "четыреста": 400, "пятьсот": 500, "шестьсот": 600, "семьсот": 700, "восемьсот": 800,
    "девятьсот": 900,
}
_KZ_UNITS = {
    "бир": 1, "еки": 2, "уш": 3, "бес": 5, "алты": 6, "жети": 7, "сегиз": 8, "тогыз": 9,
    "екеу": 2, "ушеу": 3, "тортеу": 4, "бесеу": 5, "алтау": 6, "жетеу": 7,
    "екеумиз": 2, "ушеумиз": 3, "тортеумиз": 4, "бесеумиз": 5, "алтаумыз": 6, "жетеумиз": 7,
    "екиге": 2, "ушке": 3, "тортке": 4, "беске": 5, "алтыга": 6, "жетиге": 7, "сегизге": 8, "тогызга": 9, "онга": 10,
    "екеуге": 2, "екеумизге": 2, "ушеумизге": 3, "тортеумизге": 4, "бесеумизге": 5, "экеумиз": 2,
}
_KZ_TENS = {
    "жиырма": 20, "отыз": 30, "кырык": 40, "елу": 50, "алпыс": 60, "жетпис": 70, "сексен": 80, "токсан": 90,
    "жуз": 100,
}
_THOUSAND = {"тысяч", "тысяча", "тысячи", "тысячу", "тысячей", "тысячах", "тыс", "тыщ", "тыща", "тыщи", "тыщу",
             "мын", "мынга", "мыннан", "мындай"}
_KZ_NEXT = ("адам", "киси", "мын", "порци", "дана", "жуз")


def _combine(seq: list[tuple[str, int, str]]) -> tuple[int, int]:
    """Собирает число из соседних слов. Возвращает значение и сколько слов использовано."""
    total, cur, level, k = 0, 0, 10**9, 0
    if len(seq) > 1 and seq[0][0] == "thousand" and seq[0][2] in ("тысяч", "тыщ", "тыс"):  # «тысяч 35» = 35 000
        value, used = _combine(seq[1:])
        if value < 1000:
            return value * 1000, used + 1
    for k_, (kind, value, raw) in enumerate(seq):
        k = k_
        if kind == "digits":
            if k == 0:
                cur, level = value, 0
            elif k == 1 and seq[0][0] == "digits" and len(raw) == 3 and 0 < cur < 1000:
                cur = cur * 1000 + value  # «20 000»
            elif total and cur == 0 and len(raw) == 3:
                cur, level = value, 0  # «20 тысяч 500»
            else:
                return total + cur, k
        elif kind == "thousand":
            if total or cur >= 1000:
                return total + cur, k
            total, cur, level = (cur or 1) * 1000, 0, 1000
        elif kind == "hundred":  # казахское «жүз»: «бес жүз» = 500
            if cur == 0 and level > 100:
                cur = 100
            elif 0 < cur < 10:
                cur *= 100
            else:
                return total + cur, k
            level = 100
        else:
            mag = 100 if value >= 100 else 10 if value >= 20 or kind == "kz_ten" else 1
            if mag >= level:
                return total + cur, k
            cur += value
            level = mag
    return total + cur, k + 1


def replace_number_words(text: str) -> str:
    """Заменяет числа прописью цифрами: «двадцать тысяч» → «20000», «төрт адам» → «4 адам».

    Казахское «төрт» (4) без казахской раскладки совпадает с русским «торт», а «он» (10) с местоимением «он».
    Поэтому эти два слова считаются числом только рядом со словами «адам», «мың» и подобными.
    """
    text = text.lower()
    text = re.sub(r"(?<!\d)(\d{1,3})[.,](\d{3})(?!\d)", r"\1\2", text)  # 20.000 → 20000
    text = re.sub(r"(?<!\d)(\d{1,3})[кk](?![a-zа-яәғқңөұүһі])", r"\g<1>000", text)  # 20к → 20000
    text = re.sub(r"(\d)([a-zа-яәғқңөұүһі])", r"\1 \2", text)  # 5000тг → 5000 тг
    toks = re.findall(r"\d+|[^\W\d_]+|\s+|[^\w\s]|_", text)
    folded = [fold(t) for t in toks]
    idx = [i for i, t in enumerate(toks) if t[0].isalnum()]
    following = {i: folded[idx[n + 1]] if n + 1 < len(idx) else "" for n, i in enumerate(idx)}

    def classify(i: int) -> tuple[str, int, str] | None:
        raw, f = toks[i], folded[i]
        if raw.isdigit():
            return "digits", int(raw), raw
        if f in _THOUSAND:
            return "thousand", 1000, raw
        if f == "жуз":
            return "hundred", 100, raw
        if f in _RU_UNITS:
            return "word", _RU_UNITS[f], raw
        if f in _RU_TENS:
            return "word", _RU_TENS[f], raw
        if f in _KZ_UNITS:
            return "word", _KZ_UNITS[f], raw
        if f in _KZ_TENS:
            return "word", _KZ_TENS[f], raw
        nxt = following.get(i, "")
        if f == "торт" and (raw == "төрт" or nxt.startswith(_KZ_NEXT)):
            return "word", 4, raw
        if f == "он" and (nxt in _KZ_UNITS or nxt.startswith(_KZ_NEXT) or nxt == "торт"):
            return "kz_ten", 10, raw
        return None

    out: list[str] = []
    i = 0
    while i < len(toks):
        first = classify(i) if toks[i][0].isalnum() else None
        if first is None:
            out.append(toks[i])
            i += 1
            continue
        seq, where = [first], [i]
        j = i + 1
        while j < len(toks):
            if toks[j].isspace():
                j += 1
                continue
            nxt_val = classify(j) if toks[j][0].isalnum() else None
            if nxt_val is None:
                break
            seq.append(nxt_val)
            where.append(j)
            j += 1
        value, used = _combine(seq)
        out.append(first[2] if used == 1 and first[0] == "digits" else str(value))  # «13:00» не превращаем в «13:0»
        i = where[used - 1] + 1
    return "".join(out)


def money(value: int) -> str:
    """Неразрывные пробелы, чтобы «8 118 ₸» не разорвалось на две строки."""
    return f"{value:,}".replace(",", "\u00a0") + "\u00a0₸"


def is_kazakh(text: str) -> bool:
    return any(ch in KZ_LETTERS for ch in text.lower())
