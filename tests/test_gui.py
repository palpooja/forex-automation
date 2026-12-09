from forex_app.gui import choices, split_default


def test_questions_become_clear_buttons():
    assert choices("Is this working correct, and should the journals be imported into Tally? (y/n): ")[0][1] == "y"
    assert [v for _, v in choices("    C = calculate, N = do not calculate (y): ")] == ["C", "N"]
    assert [v for _, v in choices("Type DONE once imported with no errors, or LATER to pause: ")] == ["done", "later"]
    assert choices("  EUR closing rate: ") is None


def test_default_answer_goes_in_the_box():
    assert split_default("    Reason [Zero opening]: ") == ("    Reason", "Zero opening")
    assert split_default("  USD closing rate: ") == ("  USD closing rate", "")
