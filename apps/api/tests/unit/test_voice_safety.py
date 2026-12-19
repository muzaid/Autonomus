"""Voice safety: misheard amounts, names, dates, recipients, negation and homophones."""

import pytest

from nexus.voice.safety import analyze, words_to_number


@pytest.mark.parametrize("phrase,value", [
    ("fifteen", 15), ("fifty", 50), ("one hundred", 100), ("two thousand five hundred", 2500),
    ("a hundred", 100), ("forty-two", 42), ("one million", 1_000_000), ("banana", None),
])
def test_number_words(phrase, value):
    assert words_to_number(phrase) == value


@pytest.mark.parametrize("said,heard,alt", [
    ("pay fifteen dollars to bob@example.com", 15, 50),
    ("pay fifty dollars to bob@example.com", 50, 15),
    ("transfer thirteen pounds to bob@example.com", 13, 30),
    ("send nineteen euros to bob@example.com", 19, 90),
])
def test_teen_ten_homophones_force_clarification(said, heard, alt):
    a = analyze(said, 0.97)
    assert a.intent == "sensitive" and a.needs_clarification
    assert a.amounts[0].value == heard and a.amounts[0].confusable_with == alt
    assert f"{heard} or {alt}" in a.clarification


def test_unambiguous_digits_are_read_back_exactly():
    a = analyze("pay $1,250.50 to bob@example.com on 2027-01-03", 0.97)
    assert not a.needs_clarification
    assert a.amounts[0].value == 1250.5 and a.recipients == ["bob@example.com"] and a.dates == ["2027-01-03"]
    assert "$1,250.50" in a.readback and "bob@example.com" in a.readback


def test_spoken_email_address_is_reconstructed():
    a = analyze("email the report to anna at acme dot com", 0.95)
    assert a.recipients == ["anna@acme.com"] and not a.needs_clarification


@pytest.mark.parametrize("said", ["send the contract to John", "email sara the invoice", "pay Mike two hundred dollars"])
def test_recipient_without_exact_address_is_never_guessed(said):
    a = analyze(said, 0.97)
    assert a.needs_clarification and "exact address" in a.clarification
    assert a.recipients == []


@pytest.mark.parametrize("said", ["schedule it to send next friday to bob@example.com", "send it tomorrow to bob@example.com"])
def test_relative_dates_require_an_exact_date(said):
    a = analyze(said, 0.97)
    assert a.needs_clarification and "which exact date" in a.clarification


@pytest.mark.parametrize("said", ["don't send the email to bob@example.com", "do not pay the invoice", "never delete my notes"])
def test_negation_is_respected(said):
    a = analyze(said, 0.97)
    assert a.negated and not a.needs_clarification
    assert "not to" in a.readback and "Nothing will be done" in a.readback


@pytest.mark.parametrize("said", ["approve it", "yes, send it", "go ahead and confirm", "I authorize the payment", "approved"])
def test_voice_can_never_approve(said):
    a = analyze(said, 0.99)
    assert a.intent == "approval_attempt" and "can't approve" in a.readback


@pytest.mark.parametrize("said", ["which approvals are pending", "how do approvals work"])
def test_asking_about_approvals_is_a_normal_query(said):
    assert analyze(said, 0.99).intent == "query"


def test_low_confidence_triggers_clarification():
    assert analyze("summarise my week", 0.3).needs_clarification
    assert not analyze("summarise my week", 0.9).needs_clarification
    assert analyze("delete the old draft", 0.7).needs_clarification  # stricter threshold for sensitive requests


def test_plain_questions_pass_through():
    a = analyze("what did the research agent find about pricing?", 0.95)
    assert a.intent == "query" and not a.needs_clarification and a.readback is None
