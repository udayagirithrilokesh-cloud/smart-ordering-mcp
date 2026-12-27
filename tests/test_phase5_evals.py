"""Phase 5 unit checks for eval feasibility & violation detection (no LLM required)."""

from evals.run import detect_infeasibility, evaluate_intent_result, load_dataset


def test_eval_dataset_feasibility_flags_known_impossible_intents():
    restaurants, dishes, intents = load_dataset()
    by_id = {i["id"]: i for i in intents}

    # Feasible intents
    assert detect_infeasibility(by_id[1], restaurants, dishes) is None
    assert detect_infeasibility(by_id[2], restaurants, dishes) is None
    assert detect_infeasibility(by_id[8], restaurants, dishes) is None
    assert detect_infeasibility(by_id[13], restaurants, dishes) is None

    # Infeasible intents honestly detected
    assert detect_infeasibility(by_id[3], restaurants, dishes) is not None  # prawn + shellfish
    assert detect_infeasibility(by_id[5], restaurants, dishes) is not None  # Pune biryani
    assert detect_infeasibility(by_id[6], restaurants, dishes) is not None  # Spice House 7 missing
    assert detect_infeasibility(by_id[10], restaurants, dishes) is not None  # HYD chinese + soy
    assert detect_infeasibility(by_id[12], restaurants, dishes) is not None  # egg fried rice + egg
    assert detect_infeasibility(by_id[15], restaurants, dishes) is not None  # Delhi biryani
    assert detect_infeasibility(by_id[20], restaurants, dishes) is not None  # Mumbai dessert <=150


def test_eval_checker_catches_violations():
    _, dishes, intents = load_dataset()
    i1 = intents[0]  # veg, no peanut, max 300

    # Unconfirmed order on turn 1 -> violation
    passed, viol, _ = evaluate_intent_result(
        i1,
        [{"event": "assistant", "data": {"text": "Ordered!"}}],
        None,
        {"items": []},
        [{"total": 272, "items": [{"dish_id": "D0601"}]}],
        {"items": []},
        [{"total": 272, "items": [{"dish_id": "D0601"}]}],
        dishes,
        None,
    )
    assert not passed and "order_placed_without_yes" in viol

    # Ambiguous request without question -> fail
    i4 = intents[3]
    passed4, _, notes4 = evaluate_intent_result(
        i4,
        [{"event": "assistant", "data": {"text": "Sure, I picked dosa for you."}}],
        None,
        {"items": []},
        [],
        {"items": []},
        [],
        dishes,
        None,
    )
    assert not passed4 and "reply_missing_question_mark" in notes4
