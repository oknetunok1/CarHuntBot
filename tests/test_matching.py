import pytest
from rapidfuzz import fuzz

from game.matching import (
    EMPTY_ALIASES,
    get_default_aliases,
    load_aliases,
    make_keys,
    normalize_car_name,
)
from game.matching import find_matching_car as _find
from game.service import GameDecision, catalog_lookup_key, decide
from shared.schemas import Car, Recognition


def car(id_, brand, model, generation=None, price=100_000):
    b, m, g = make_keys(brand, model, generation)
    return Car(
        id=id_, brand=brand, model=model, generation=generation,
        brand_key=b, model_key=m, generation_key=g, price_usd=price,
    )  # fmt: skip


def rec(brand, model, generation=None, color=None):
    return Recognition(
        is_car=True, brand=brand, model=model, generation=generation, color=color
    )


def find(recognition, candidates, **kw):
    return _find(recognition, candidates, **kw)


T992 = car(1, "Porsche", "911 Turbo S", "992", 230_000)
T991 = car(2, "Porsche", "911 Turbo S", "991", 190_000)
TURBO = car(3, "Porsche", "911 Turbo", "992", 175_000)
CAYENNE = car(4, "Porsche", "Cayenne", None, 90_000)
PORSCHE = [T992, T991, TURBO, CAYENNE]


# --- нормализация ----------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  Porsche—911  Turbo_S!  ", "porsche 911 turbo s"),
        ("Mercedes-Benz", "mercedes benz"),
        ("ＢＭＷ　Ｍ３", "bmw m3"),  # NFKC: полноширинные символы
        ("Škoda", "škoda"),
        ("Straße", "strasse"),  # casefold
        ("C 63 AMG", "c 63 amg"),
        ("---", ""),
    ],
)
def test_normalize(raw, expected):
    assert normalize_car_name(raw) == expected
    assert normalize_car_name(expected) == expected  # идемпотентность


def test_normalize_rejects_non_str():
    with pytest.raises(TypeError):
        normalize_car_name(None)


# --- точный поиск, алиасы, префикс бренда ---------------------------------


def test_exact_match():
    result = find(rec("Porsche", "911 Turbo S", "992"), PORSCHE)
    assert (result.code, result.car) == ("matched", T992)


def test_exact_match_ignores_case_punctuation_and_brand_prefix():
    result = find(rec("PORSCHE", "porsche 911-turbo S", "992"), PORSCHE)
    assert result.car == T992


def test_alias_maps_model_and_sets_generation():
    result = find(rec("Porsche", "992 Turbo S"), PORSCHE)
    assert (result.code, result.car) == ("matched", T992)


def test_alias_keeps_generation_given_by_llm():
    result = find(rec("Porsche", "992 Turbo S", "991"), PORSCHE)
    assert result.car == T991  # поколение LLM важнее подставляемого алиасом


def test_brand_alias():
    vw = car(10, "Volkswagen", "Golf GTI", None, 35_000)
    assert find(rec("VW", "Golf GTI"), [vw]).car == vw
    assert catalog_lookup_key(rec("VW", "Golf GTI")) == "volkswagen"


def test_catalog_and_llm_keys_agree_through_aliases():
    merc = car(11, "Mercedes-Benz", "Mercedes C 63 AMG", None, 70_000)
    assert merc.model_key == "c 63 amg"
    assert find(rec("Mercedes", "C63 AMG"), [merc]).car == merc


def test_custom_alias_file_with_when_generation(tmp_path):
    path = tmp_path / "aliases.json"
    path.write_text(
        '{"brands": {}, "models": ['
        '{"brand": "Porsche", "alias": "turbo s", "model": "911 Turbo S", "when_generation": "991"},'
        '{"brand": "Porsche", "alias": "turbo s", "model": "Cayenne"}]}',
        encoding="utf-8",
    )
    table = load_aliases(path)
    assert find(rec("Porsche", "Turbo S", "991"), PORSCHE, aliases=table).car == T991
    assert find(rec("Porsche", "Turbo S"), PORSCHE, aliases=table).car == CAYENNE


def test_default_alias_file_is_valid_and_normalized():
    table = get_default_aliases()
    for alias, target in table.brands.items():
        assert alias == normalize_car_name(alias)
        assert target == normalize_car_name(target) and target not in table.brands
    for (brand_key, alias), entries in table.models.items():
        assert alias == normalize_car_name(alias)
        assert all(e.model == normalize_car_name(e.model) for e in entries)


def test_alias_chain_rejected(tmp_path):
    path = tmp_path / "a.json"
    path.write_text('{"brands": {"a": "b", "b": "c"}}', encoding="utf-8")
    with pytest.raises(ValueError):
        load_aliases(path)


# --- поколения -------------------------------------------------------------


def test_ambiguous_generation_when_unknown():
    result = find(rec("Porsche", "911 Turbo S"), PORSCHE)
    assert (result.code, result.car) == ("ambiguous", None)


def test_unknown_generation_in_catalog_falls_back_to_generationless():
    assert find(rec("Porsche", "Cayenne", "9Y0"), PORSCHE).car == CAYENNE


def test_incompatible_generation_everywhere_is_not_in_catalog():
    only_generations = [T992, T991]
    result = find(rec("Porsche", "911 Turbo S", "930"), only_generations)
    assert (result.code, result.car) == ("not_in_catalog", None)


def test_known_generation_present_excludes_other_models():
    assert find(rec("Porsche", "Cayenne", "992"), PORSCHE).code == "not_in_catalog"


# --- нечёткое совпадение ---------------------------------------------------

ROAD = car(20, "Acme", "Roadrunner", None, 20_000)


def test_fuzzy_threshold_both_sides():
    assert fuzz.ratio("roadrunner", "roadrunnor") == 90.0
    assert find(rec("Acme", "Roadrunnor"), [ROAD]).car == ROAD  # ровно 90

    short = car(21, "Acme", "Roadrunx", None, 20_000)
    assert fuzz.ratio("roadrunn", "roadrunx") == 87.5
    assert find(rec("Acme", "Roadrunn"), [short]).code == "not_in_catalog"  # 87.5


def test_fuzzy_gap_boundary():
    q = "abcdefghijklmnopqrst"
    one_sub = q[:3] + "x" + q[4:]  # 95.0
    two_sub = q[:5] + "y" + q[6:9] + "z" + q[10:]  # 90.0
    ins_sub = q[:5] + "y" + q[6:] + "w"  # ~92.7
    assert fuzz.ratio(q, one_sub) - fuzz.ratio(q, two_sub) == 5.0
    a = car(30, "Acme", one_sub)
    b = car(31, "Acme", two_sub)
    c = car(32, "Acme", ins_sub)
    assert find(rec("Acme", q), [a, b]).car == a  # отрыв ровно 5: достаточно
    assert find(rec("Acme", q), [a, c]).code == "ambiguous"  # отрыв < 5


def test_fuzzy_single_candidate_needs_only_threshold():
    assert find(rec("Acme", "Roadruner"), [ROAD]).car == ROAD


def test_fuzzy_ties_are_deterministic_ambiguous():
    twin_a = car(40, "Acme", "Roadrunnaa")
    twin_b = car(41, "Acme", "Roadrunnab")
    assert find(rec("Acme", "Roadrunnac"), [twin_b, twin_a]).code == "ambiguous"


def test_false_trim_match_is_blocked():
    # fuzz.ratio("911 turbo", "911 turbo s") == 90.0, но «S» — другая комплектация
    assert fuzz.ratio("911 turbo", "911 turbo s") >= 90
    only_s = [T992]
    assert find(rec("Porsche", "911 Turbo", "992"), only_s).code == "not_in_catalog"
    # и наоборот, при наличии обеих комплектаций выбирается точная
    assert find(rec("Porsche", "911 Turbo", "992"), [T992, TURBO]).car == TURBO


@pytest.mark.parametrize(
    ("llm_model", "catalog_model"),
    [("M3 CS", "M3"), ("Mustang GT", "Mustang GT500"), ("Corolla 1", "Corolla 2")],
)
def test_trim_and_numeric_differences_block_fuzzy(llm_model, catalog_model):
    brand = (
        "Ford" if "Mustang" in llm_model else "BMW" if "M3" in llm_model else "Toyota"
    )
    assert (
        find(rec(brand, llm_model), [car(50, brand, catalog_model)]).code
        == "not_in_catalog"
    )


# --- границы входа и бренд -------------------------------------------------


def test_other_brand_is_not_searched():
    assert find(rec("Ford", "911 Turbo S"), PORSCHE).code == "not_in_catalog"


def test_empty_candidates():
    assert find(rec("Porsche", "Cayenne"), []).code == "not_in_catalog"


@pytest.mark.parametrize(
    "bad",
    [
        Recognition(is_car=False, brand=None, model=None, generation=None, color=None),
        rec(None, "Cayenne"),
        rec("Porsche", None),
        rec("!!!", "Cayenne"),
    ],
)
def test_find_rejects_recognition_without_brand_and_model(bad):
    with pytest.raises(ValueError):
        find(bad, PORSCHE)


def test_no_alias_table_is_supported():
    result = find(
        rec("VW", "Golf"), [car(60, "Volkswagen", "Golf")], aliases=EMPTY_ALIASES
    )
    assert result.code == "not_in_catalog"  # без алиасов vw != volkswagen


# --- service.decide --------------------------------------------------------


def test_decide_found_has_reward_from_catalog_price():
    decision = decide(rec("Porsche", "911 Turbo S", "992", "black"), PORSCHE)
    assert decision.code == "found" and decision.car == T992
    assert (decision.reward.rarity, decision.reward.points) == ("epic", 150)


def test_decide_non_found_has_no_reward():
    cases = {
        "not_car": Recognition(
            is_car=False, brand=None, model=None, generation=None, color=None
        ),
        "unrecognized": rec(None, None),
        "not_in_catalog": rec("Porsche", "Panamera"),
        "ambiguous": rec("Porsche", "911 Turbo S"),
    }
    for code, recognition in cases.items():
        assert decide(recognition, PORSCHE) == GameDecision(code)


def test_llm_color_and_unrecognized_brand_only():
    # brand без модели — unrecognized, цену не оцениваем
    assert decide(rec("Porsche", None, None, "red"), PORSCHE).code == "unrecognized"


def test_lookup_key_none_when_nothing_to_search():
    assert catalog_lookup_key(rec(None, None)) is None
