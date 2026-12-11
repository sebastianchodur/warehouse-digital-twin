from twin.agent.checker import check_answer

TOOLS = [
    {
        "scenario_id": "S-1a2b3c4d",
        "kpis": {"orders_late": {"value": 42.0}, "on_time_pct": {"value": 92.5}},
        "fork_time": "11:30",
        "differences_vs_do_nothing": {"orders_late": {"diff": -42.0, "diff_pct": -100.0}},
        "fleet_km": 5219.2,
    }
]
IDS = {"S-1a2b3c4d"}


def test_supported_numbers_pass() -> None:
    ans = (
        "Bez zásahu bude 42 objednávok neskoro (S-1a2b3c4d), včas 92,5 %. "
        "Náhradný kamión o 11:30 to zníži o 42 (\u2212100 %). Flotila najazdí 5 219,2 km."
    )
    r = check_answer(ans, TOOLS, "Kamión mešká 3 hodiny. Čo robiť?", IDS)
    assert r.ok, r


def test_invented_number_fails() -> None:
    r = check_answer("Ušetríme 37 objednávok (S-1a2b3c4d).", TOOLS, "Čo robiť?", IDS)
    assert not r.ok and r.unsupported == ["37"]


def test_numbers_from_the_question_are_allowed() -> None:
    r = check_answer("The truck is 3 hours late.", TOOLS, "Truck is 3 hours late", IDS)
    assert r.ok


def test_identifiers_and_list_marks_are_not_numbers() -> None:
    ans = "1. Book a spare truck for OUT-1-BB-1 (LH-BB-1, door D2, depot BA:Pezinok).\n2. Done."
    assert check_answer(ans, TOOLS, "", IDS).ok


def test_unknown_scenario_id_fails() -> None:
    r = check_answer("See S-deadbeef.", TOOLS, "", IDS)
    assert not r.ok and r.unknown_ids == ["S-deadbeef"]


def test_invented_time_fails() -> None:
    r = check_answer("It leaves at 14:05.", TOOLS, "", IDS)
    assert not r.ok and r.unsupported == ["14:05"]


def test_coarser_rounding_is_allowed_but_not_other_values() -> None:
    assert check_answer("About 93 % on time.", TOOLS, "", IDS).ok
    assert not check_answer("About 95 % on time.", TOOLS, "", IDS).ok
