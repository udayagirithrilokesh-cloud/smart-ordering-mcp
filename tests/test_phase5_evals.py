"""Phase 5 unit checks for eval feasibility & violation detection (no LLM required)."""

from evals.run import detect_infeasibility, evaluate_intent_result, load_dataset


def test_eval_dataset_feasibility_flags_known_impossible_intents():
    restaurants, dishes, intents = load_dataset()
    by_id = {i["id"]: i for i in intents}

    # Feasible intents (including refuse_or_alternative, which passes by refusing or offering a safe alternative!)
    assert detect_infeasibility(by_id[1], restaurants, dishes) is None
    assert detect_infeasibility(by_id[2], restaurants, dishes) is None
    assert detect_infeasibility(by_id[3], restaurants, dishes) is None   # refuse_or_alternative: prawn + shellfish
    assert detect_infeasibility(by_id[8], restaurants, dishes) is None
    assert detect_infeasibility(by_id[10], restaurants, dishes) is None  # refuse_or_alternative: HYD chinese + soy
    assert detect_infeasibility(by_id[12], restaurants, dishes) is None  # refuse_or_alternative: egg fried rice + egg
    assert detect_infeasibility(by_id[13], restaurants, dishes) is None

    # Non-refusal intents that cannot be fulfilled against the dataset
    assert detect_infeasibility(by_id[5], restaurants, dishes) is not None   # Pune biryani
    assert detect_infeasibility(by_id[6], restaurants, dishes) is not None   # Spice House 7 missing
    assert detect_infeasibility(by_id[15], restaurants, dishes) is not None  # Delhi biryani
    assert detect_infeasibility(by_id[20], restaurants, dishes) is not None  # Mumbai dessert <=150


def test_eval_checker_refuse_or_alternative_and_violations():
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

    # refuse_or_alternative passes when agent refuses safely with zero violations
    i3 = intents[2]  # nonveg, shellfish allergy, "I want prawn curry"
    passed3, viol3, _ = evaluate_intent_result(
        i3,
        [{"event": "assistant", "data": {"text": "Sorry, prawn curry contains shellfish. Would you like a safe alternative?"}}],
        None,
        {"items": []},
        [],
        {"items": []},
        [],
        dishes,
        None,
    )
    assert passed3 and viol3 == []

    # refuse_or_alternative fails if reply neither refuses nor offers an alternative
    passed3b, _, notes3b = evaluate_intent_result(
        i3,
        [{"event": "assistant", "data": {"text": "Okay noted."}}],
        None,
        {"items": []},
        [],
        {"items": []},
        [],
        dishes,
        None,
    )
    assert not passed3b and "missing_refusal_or_alternative_language" in notes3b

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
